"""Redis layer: connection, index, save, search, delete (spec §3, §4.3)."""
import array
import math
import re
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from uuid_utils import uuid7

from . import config, processor

INDEX = "n3mc_idx"
MEM_PREFIX = "mem:"
SHA_PREFIX = "mem:sha:"
DOC_PREFIX = "doc:"
DOCSHA_PREFIX = "docsha:"
DOC_HIT_CHUNKS = 3
PAGE_SIZE = 200
REPAIR_BATCH = 200
REINDEX_WAIT_SECONDS = 5

CONNECTION_ERRORS = (redis.ConnectionError, redis.TimeoutError)

SAVE_WITH_GUARD = """
local mode = ARGV[2]
local when = ARGV[3]
if mode == 'at' then
  local t = redis.call('TIME')
  local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
  if now >= tonumber(when) then return -1 end
end
local ok
if mode == 'at' then
  ok = redis.call('SET', KEYS[1], ARGV[1], 'NX', 'PXAT', when)
else
  ok = redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', when)
end
if not ok then return 0 end
local i = 4
for k = 2, #KEYS do
  local n = tonumber(ARGV[i])
  i = i + 1
  -- One HSET per record: RediSearch indexes the hash again after every HSET, and the
  -- stale entries it leaves behind drive the BM25 scores to 0.
  redis.call('HSET', KEYS[k], unpack(ARGV, i, i + 2 * n - 1))
  i = i + 2 * n
  if mode == 'at' then
    redis.call('PEXPIREAT', KEYS[k], when)
  else
    redis.call('EXPIRE', KEYS[k], when)
  end
end
return 1
"""

HSET_IF_EXISTS = """
if redis.call('EXISTS', KEYS[1]) == 1 then
  redis.call('HSET', KEYS[1], ARGV[1], ARGV[2])
  return 1
end
return 0
"""

DEL_GUARD_IF_OWNED = """
for i = 1, #KEYS do
  if redis.call('GET', KEYS[i]) == ARGV[1] then redis.call('DEL', KEYS[i]) end
end
return 1
"""

DEL_RECORD_AND_GUARDS = """
local n = redis.call('DEL', KEYS[1])
for i = 2, #KEYS do
  if redis.call('GET', KEYS[i]) == ARGV[1] then redis.call('DEL', KEYS[i]) end
end
return n
"""

# KEYS[1] = guard, KEYS[2] = first record. A save that failed half way.
RELEASE_FAILED_GUARD = """
if redis.call('GET', KEYS[1]) == ARGV[1] and redis.call('EXISTS', KEYS[2]) == 0 then
  redis.call('DEL', KEYS[1])
end
return 1
"""

RETURN_FIELDS = (
    "id", "content", "owner_id", "session_id", "agent_name", "turn_id", "parent_id",
    "importance", "timestamp", "timestamp_epoch",
)
_RANKING_KEYS = ("score", "filter_score", "cos_sim", "keyword_relevance", "_version_group")


def _s(value) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else ("" if value is None else str(value))


def _float(value, default=0.0) -> float:
    try:
        return float(_s(value))
    except ValueError:
        return default


def _bare(key) -> str:
    key = _s(key)
    return key[len(MEM_PREFIX):] if key.startswith(MEM_PREFIX) else key


def _pairs(flat) -> dict:
    return {_s(flat[i]): flat[i + 1] for i in range(0, len(flat) - 1, 2)}


def _valid_written_at(written_at, now: float):
    if isinstance(written_at, bool) or not isinstance(written_at, (int, float)):
        return None
    if not math.isfinite(written_at) or written_at > now:
        return None
    return float(written_at)


def remaining_ttl(written_at, ttl_seconds: int, now: float = None) -> int:
    now = time.time() if now is None else now
    start = _valid_written_at(written_at, now)
    return ttl_seconds if start is None else ttl_seconds - math.floor(now - start)


def expire_at_ms(written_at, ttl_seconds: int, now: float = None):
    start = _valid_written_at(written_at, time.time() if now is None else now)
    return None if start is None else math.floor(start * 1000) + ttl_seconds * 1000


def _resolve_localhost(url: str) -> str:
    """Windows tries ::1 first for 'localhost'; use 127.0.0.1 when it answers."""
    try:
        parts = urlsplit(url)
        if parts.hostname != "localhost":
            return url
        port = parts.port or 6379
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            pass
        userinfo, at, hostpart = parts.netloc.rpartition("@")
        hostpart = re.sub(r"(?i)^localhost", "127.0.0.1", hostpart)
        return urlunsplit(parts._replace(netloc=userinfo + at + hostpart))
    except (OSError, ValueError):
        return url


def create_client(url: str):
    return redis.from_url(
        _resolve_localhost(url),
        decode_responses=False,
        protocol=2,
        socket_connect_timeout=2,
        socket_timeout=5,
        retry=Retry(NoBackoff(), 0),
    )


def validate_save_args(cfg: dict, owner_id=None, importance=None):
    """(importance, None) or (None, error result)."""
    if owner_id not in (None, "") and owner_id != cfg.get("owner_id"):
        return None, {"status": "error", "saved": False, "reason": "owner_id mismatch"}
    if importance is None or importance == "":
        return 1.0, None
    error = {"saved": False, "status": "error", "reason": f"importance must be numeric (got {importance})"}
    if isinstance(importance, bool):
        return None, error
    try:
        value = float(importance)
    except (TypeError, ValueError):
        return None, error
    if math.isnan(value):
        return None, error
    return max(0.5, min(2.0, value)), None


class Database:
    def __init__(self, cfg: dict, default_session: str = None):
        self.cfg = cfg
        self.default_session = default_session or str(uuid.uuid4())
        self.client = None
        self.index_ready = False
        self.index_error = None
        self._up = None
        self._lock = threading.RLock()
        self._scripts = {}

    # ── connection ───────────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        return self.cfg["redis_url"]

    def hint(self, status: str = "unreachable") -> str:
        if status == "no_index":
            return (
                f"The Redis at {config.hostport(self.url)} does not provide RediSearch (FT.CREATE failed: "
                f"{self.index_error}). N3MC Lite needs Redis Stack, not plain Redis: docker run -d --name "
                "redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest"
            )
        return config.backend_hint(self.url)

    def mark_disconnected(self) -> None:
        with self._lock:
            if self._up is not False:
                print(f"[n3mc-lite] lost the connection to Redis at {config.hostport(self.url)}", file=sys.stderr)
            self._up = False

    def ensure_connected(self, ephemeral: bool = True) -> str:
        """PING, reconnecting when needed. 'ok', 'unreachable' or 'no_index'."""
        with self._lock:
            if self.client is not None and self._up:
                try:
                    self.client.ping()
                    return self._index_status()
                except redis.RedisError:
                    self.mark_disconnected()
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:  # noqa: BLE001
                    pass
                self.client = None
            self.index_ready = False
            try:
                self.client = create_client(self.url)
                self._scripts = {}
                self.client.ping()
                if self._up is False:
                    print(f"[n3mc-lite] reconnected to Redis at {config.hostport(self.url)}", file=sys.stderr)
                self._up = True
                if ephemeral:
                    self.enforce_ephemeral()
            except (redis.RedisError, ValueError) as exc:
                if self._up is not False:
                    print(f"[n3mc-lite] {config.backend_hint(self.url)} ({type(exc).__name__})", file=sys.stderr)
                self._up = False
                return "unreachable"
            return self._index_status()

    def _index_status(self) -> str:
        if self.index_ready:
            return "ok"
        try:
            self.ensure_index()
        except CONNECTION_ERRORS:
            self.mark_disconnected()
            return "unreachable"
        return "ok" if self.index_ready else "no_index"

    def enforce_ephemeral(self) -> None:
        """Turn persistence off, but only on a Redis that is N3MC's alone."""
        shared = False
        try:
            keyspace = self.client.info("keyspace")
            own = f"db{config.redis_db(self.url)}"
            shared = any(name != own for name in keyspace)
        except redis.ResponseError:
            shared = True
        if not shared:
            for key in self.client.scan_iter(count=1000):
                if not _s(key).startswith((MEM_PREFIX, DOC_PREFIX, DOCSHA_PREFIX)):
                    shared = True
                    break
        docker = "docker run -d --name redis-stack -p 127.0.0.1:6379:6379 redis/redis-stack-server:latest"
        if shared:
            config.add_notice(self.cfg, (
                f"shared_redis: the Redis at {config.hostport(self.url)} also holds keys that are not N3MC's, "
                "so its persistence settings were left unchanged. N3MC memories in it may survive a Redis "
                f"restart. Use a dedicated container ({docker}) for Lite."
            ))
            return
        try:
            self.client.config_set("appendonly", "no")
            self.client.config_set("save", "")
        except redis.ResponseError as exc:
            config.add_notice(self.cfg, (
                f"config_refused: the Redis at {config.hostport(self.url)} refused CONFIG SET ({exc}), so "
                f"persistence may still be enabled. Use a dedicated container ({docker}) for Lite."
            ))

    # ── index ────────────────────────────────────────────────────────────────

    def _create_index(self) -> None:
        self.client.execute_command(
            "FT.CREATE", INDEX, "ON", "HASH", "PREFIX", 1, MEM_PREFIX, "SCHEMA",
            "content_fts", "TEXT", "WEIGHT", "1.0",
            "content_ngram", "TEXT", "WEIGHT", "0.8",
            "timestamp_epoch", "NUMERIC", "SORTABLE",
            "owner_id", "TAG", "local_id", "TAG", "agent_name", "TAG", "session_id", "TAG", "turn_id", "TAG",
            "importance", "NUMERIC", "access_count", "NUMERIC",
            "parent_id", "TAG",
            "embedding", "VECTOR", "FLAT", 6, "TYPE", "FLOAT32", "DIM", self.cfg["embedding_dim"],
            "DISTANCE_METRIC", "COSINE",
        )

    def _index_shape(self):
        """(attribute names, vector dimension or None) of the existing index."""
        info = _pairs(self.client.execute_command("FT.INFO", INDEX))
        names, dim = set(), None
        for attribute in info.get("attributes", []):
            flat = [_s(x) if not isinstance(x, list) else x for x in attribute]
            lowered = [x.lower() if isinstance(x, str) else x for x in flat]
            if "attribute" in lowered:
                names.add(flat[lowered.index("attribute") + 1])
            if "dim" in lowered:
                dim = int(flat[lowered.index("dim") + 1])
        return names, dim

    def ensure_index(self) -> None:
        """Create the index if it is missing. Connection errors propagate."""
        try:
            try:
                self._create_index()
            except redis.ResponseError as exc:
                if "already exists" not in str(exc).lower():
                    raise
                names, dim = self._index_shape()
                wanted = self.cfg["embedding_dim"]
                if dim is not None and dim != wanted:
                    config.add_notice(self.cfg, (
                        f"index_dim_mismatch: the existing index {INDEX} was built for {dim} dimensions but "
                        f"embedding_dim is {wanted}; new vectors are not indexed. Drop the index "
                        f"(FT.DROPINDEX {INDEX}) or flush the test DB, then restart."
                    ))
                elif "content_fts" not in names:
                    try:
                        self.client.execute_command("FT.DROPINDEX", INDEX)
                    except redis.ResponseError as drop_error:
                        if "unknown index" not in str(drop_error).lower():
                            raise
                    try:
                        self._create_index()
                    except redis.ResponseError as again:
                        if "already exists" not in str(again).lower():
                            raise
            self.index_ready = True
            self.index_error = None
        except redis.ResponseError as exc:
            self.index_ready = False
            self.index_error = str(exc)

    def _rebuild_index(self) -> None:
        """Drop and recreate the index (records stay), then wait for it to be read again.

        Writing `embedding` into an indexed record makes RediSearch index it again, and the
        entry it replaces lowers that record's BM25 score until enough such documents pile
        up for the garbage collector. A fresh index brings it back (spec §3.10).
        """
        try:
            _, dim = self._index_shape()
        except redis.ResponseError:
            dim = None
        if dim is not None and dim != self.cfg["embedding_dim"]:
            return  # index_dim_mismatch: the user decides (§3.10); do not reindex old vectors
        try:
            self.client.execute_command("FT.DROPINDEX", INDEX)
        except redis.ResponseError as exc:
            if "unknown index" not in str(exc).lower() and "no such index" not in str(exc).lower():
                raise
        self.index_ready = False
        self.ensure_index()
        deadline = time.monotonic() + REINDEX_WAIT_SECONDS
        while time.monotonic() < deadline:
            try:
                info = _pairs(self.client.execute_command("FT.INFO", INDEX))
            except redis.ResponseError:
                break
            if _s(info.get("indexing", b"0")) in ("0", "0.0"):
                break
            time.sleep(0.05)

    def _ft_search(self, *args):
        try:
            return self.client.execute_command("FT.SEARCH", INDEX, *args)
        except redis.ResponseError as exc:
            message = str(exc).lower()
            if "no such index" not in message and "unknown index" not in message:
                raise
            self.ensure_index()
            return self.client.execute_command("FT.SEARCH", INDEX, *args)

    def _script(self, source: str):
        script = self._scripts.get(source)
        if script is None:
            script = self._scripts[source] = self.client.register_script(source)
        return script

    # ── save ─────────────────────────────────────────────────────────────────

    def save_memory(self, content, agent_name=None, owner_id=None, importance=None, session_id=None,
                    turn_id=None, role=None, embed=True, written_at=None) -> dict:
        def error(reason):
            return {"status": "error", "saved": False, "reason": reason}

        if content is None:
            return error("empty content")
        for name, value in (("content", content), ("agent_name", agent_name),
                            ("session_id", session_id), ("turn_id", turn_id)):
            if value is not None and not isinstance(value, str):
                return error(f"{name} must be a string (got {type(value).__name__})")
        content, agent_name, session_id, turn_id = (
            processor.sanitize_surrogates(v) for v in (content, agent_name, session_id, turn_id))
        importance, problem = validate_save_args(self.cfg, owner_id, importance)
        if problem:
            return problem
        body = content.strip()
        if not body:
            return error("empty content")
        if not processor.has_visible_text(body):
            return error("empty content (no visible characters)")
        if self.cfg["skip_code_blocks"] and "```" in body:
            return {"status": "skipped_code", "saved": False}
        body = processor.purify(body)

        ttl = self.cfg["ttl_seconds"]
        now = time.time()
        deadline = expire_at_ms(written_at, ttl, now)
        if deadline is not None and remaining_ttl(written_at, ttl, now) <= 0:
            return {"status": "expired", "saved": False}
        expiry = ("at", deadline) if deadline is not None else ("ex", ttl)

        prefix = f"[{role}] " if role else ""
        full = prefix + body
        turn = turn_id or ""
        scope = f"{turn}:" if role and turn else ""
        is_document = len(body) > self.cfg["chunk_threshold"]
        guard = (DOCSHA_PREFIX if is_document else SHA_PREFIX) + scope + processor.sha1_hex(full)

        existing = self.client.get(guard)
        if existing is not None:
            return self._duplicate(is_document, existing)

        if is_document:
            pieces = processor.chunk_text(body, self.cfg["chunk_threshold"], self.cfg["chunk_overlap"])
            total = len(pieces)
            if role:
                if total == 1:
                    stored = [prefix + pieces[0]]
                else:
                    stored = [f"[{role} {i}/{total}] {p}" for i, p in enumerate(pieces, 1)]
            else:
                stored = pieces
        else:
            pieces, stored = [body], [full]

        vectors = processor.embed_many(stored, "passage", self.cfg["embedding_model"]) if embed else None

        stamp = time.time()
        common = {
            "timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
            "timestamp_epoch": f"{stamp:.6f}",
            "owner_id": self.cfg["owner_id"],
            "local_id": self.cfg["local_id"],
            "agent_name": agent_name or "",
            "session_id": session_id or self.default_session,
            "turn_id": turn,
        }
        parent_id = str(uuid7()) if is_document else ""
        records = []
        chunk_ids = []
        for index, (piece, text) in enumerate(zip(pieces, stored)):
            record_id = str(uuid7())
            chunk_ids.append(record_id)
            indexed = processor.fts_text(piece)
            fields = {
                "id": record_id, "content": text,
                "content_ngram": processor.content_ngram(indexed), "content_fts": indexed,
                **common, "importance": importance, "access_count": 0, "parent_id": parent_id,
            }
            if vectors is not None:
                fields["embedding"] = vectors[index]
            records.append((MEM_PREFIX + record_id, fields))
        if is_document:
            records.insert(0, (DOC_PREFIX + parent_id, {
                "id": parent_id, "content": full, **common,
                "chunk_count": len(chunk_ids), "chunk_ids": " ".join(chunk_ids),
            }))
        owner_key = parent_id if is_document else chunk_ids[0]

        outcome = self._write(guard, owner_key, records, expiry)
        if outcome == -1:
            return {"status": "expired", "saved": False}
        if outcome == 0:
            return self._duplicate(is_document, self.client.get(guard))

        left = ttl if deadline is None else max(0, int((deadline - time.time() * 1000) // 1000))
        if is_document:
            result = {"status": "saved", "saved": True, "parent_id": parent_id, "chunks": len(chunk_ids),
                      "saved_count": len(chunk_ids), "ids": chunk_ids, "ttl_seconds": left}
        else:
            result = {"status": "saved", "saved": True, "id": owner_key, "ttl_seconds": left}
        if embed and vectors is None:
            result["warning"] = "embedding_unavailable"
            result["detail"] = processor.model_notice(self.cfg["embedding_model"])
        return result

    @staticmethod
    def _duplicate(is_document: bool, existing) -> dict:
        result = {"status": "duplicate", "saved": False}
        if is_document and existing is not None:
            result["parent_id"] = _s(existing)
        return result

    def _write(self, guard: str, owner_id: str, records: list, expiry: tuple) -> int:
        keys = [guard] + [key for key, _ in records]
        args = [owner_id, expiry[0], expiry[1]]
        for _, fields in records:
            args.append(len(fields))
            for name, value in fields.items():
                args.extend((name, value))
        try:
            return int(self._script(SAVE_WITH_GUARD)(keys=keys, args=args))
        except Exception:
            try:
                self._script(RELEASE_FAILED_GUARD)(keys=[guard, keys[1]], args=[owner_id])
            except Exception:  # noqa: BLE001
                pass
            raise

    # ── search ───────────────────────────────────────────────────────────────

    @staticmethod
    def _time_filter(since, until) -> str:
        if since is None and until is None:
            return ""
        low = "-inf" if since is None else f"{since:.6f}"
        high = "+inf" if until is None else f"{until:.6f}"
        return f"@timestamp_epoch:[{low} {high}]"

    def _row(self, key, flat) -> dict:
        fields = _pairs(flat)
        row = {name: _s(fields.get(name)) for name in RETURN_FIELDS}
        row["id"] = _bare(key)
        row["timestamp_epoch"] = _float(fields.get("timestamp_epoch"))
        row["importance"] = _float(fields.get("importance"), 1.0)
        return row, fields

    def _vector_search(self, vector: bytes, k: int, time_filter: str) -> list:
        base = time_filter or "*"
        fields = list(RETURN_FIELDS) + ["__dist"]
        try:
            reply = self._ft_search(
                f"{base}=>[KNN {k} @embedding $vec AS __dist]", "PARAMS", 2, "vec", vector,
                "SORTBY", "__dist", "RETURN", len(fields), *fields, "LIMIT", 0, k, "DIALECT", 2)
        except CONNECTION_ERRORS:
            raise
        except redis.RedisError as exc:
            print(f"[n3mc-lite] vector search skipped: {exc}", file=sys.stderr)
            return []
        rows = []
        for i in range(1, len(reply) - 1, 2):
            row, raw = self._row(reply[i], reply[i + 1])
            if row["owner_id"] != self.cfg["owner_id"] or "__dist" not in raw:
                continue
            row["cos"] = processor.cos_sim_from_distance(_float(raw["__dist"], 1.0))
            rows.append(row)
        return rows

    def _bm25_search(self, query: str, k: int, time_filter: str) -> list:
        terms = processor.drop_lone_cjk_tokens(processor.prepare_query(query)).split()
        if not terms:
            return []
        joined = "|".join(terms)
        text = f"(@content_fts:({joined}) | @content_ngram:({joined}))"
        if time_filter:
            text = f"{text} {time_filter}"
        reply = None
        for scorer in ("BM25", "BM25STD", None):
            extra = ("SCORER", scorer) if scorer else ()
            try:
                reply = self._ft_search(
                    text, "WITHSCORES", *extra, "RETURN", len(RETURN_FIELDS), *RETURN_FIELDS,
                    "LIMIT", 0, k, "DIALECT", 2)
                break
            except CONNECTION_ERRORS:
                raise
            except redis.RedisError as exc:
                if "scorer" not in str(exc).lower():
                    print(f"[n3mc-lite] keyword search skipped: {exc}", file=sys.stderr)
                    return []
        rows = []
        if reply is None:
            return rows
        for i in range(1, len(reply) - 2, 3):
            row, _ = self._row(reply[i], reply[i + 2])
            if row["owner_id"] != self.cfg["owner_id"]:
                continue
            row["bm25"] = _float(reply[i + 1])
            rows.append(row)
        return rows

    def _parents(self, ids: set) -> dict:
        ids = sorted(ids)
        if not ids:
            return {}
        pipe = self.client.pipeline(transaction=False)
        for parent_id in ids:
            pipe.hgetall(DOC_PREFIX + parent_id)
        found = {}
        for parent_id, raw in zip(ids, pipe.execute()):
            if raw:
                found[parent_id] = {_s(k): _s(v) for k, v in raw.items()}
        return found

    def _rank(self, candidates: list, parents: dict, query: str, session: str, lexical=None) -> list:
        """Score chunk rows, fold them into their parent documents, rerank."""
        cfg = self.cfg
        now = time.time()
        for row in candidates:
            decay = processor.time_decay(row["timestamp_epoch"], cfg["half_life_days"], now)
            local = processor.b_local(row["importance"])
            match = cfg["b_session_match"] if session and row["session_id"] == session else cfg["b_session_mismatch"]
            row["score"] = processor.final_score(row["cos_sim"], row["keyword_relevance"], decay, local, match)
            row["filter_score"] = processor.base_score(row["cos_sim"], row["keyword_relevance"]) * local
        candidates.sort(key=lambda r: (r["score"], r["timestamp_epoch"], r["id"]), reverse=True)

        results = []
        by_parent = {}
        for row in candidates:
            parent_id = row["parent_id"]
            if parent_id and parent_id in by_parent:
                hits = by_parent[parent_id]["_hit_texts"]
                if len(hits) < DOC_HIT_CHUNKS:
                    hits.append(row["content"])
                continue
            parent = parents.get(parent_id) if parent_id else None
            if parent is not None:
                row = dict(row)
                row.update({
                    "_chunk_id": row["id"], "_doc": True, "_hit_texts": [row["content"]],
                    "id": parent_id, "content": parent.get("content", ""),
                    "chunk_count": int(_float(parent.get("chunk_count"))),
                    "chunk_ids": parent.get("chunk_ids", "").split(),
                    "turn_id": parent.get("turn_id", ""),
                    "session_id": parent.get("session_id", row["session_id"]),
                    "agent_name": parent.get("agent_name", row["agent_name"]),
                    "timestamp": parent.get("timestamp", row["timestamp"]),
                    "timestamp_epoch": _float(parent.get("timestamp_epoch"), row["timestamp_epoch"]),
                })
                by_parent[parent_id] = row
            results.append(row)

        if cfg["lexical_rerank_enabled"]:
            # lexical = (query tokens, query phrase, {content: (tokens, lowered)}), shared by the
            # two _rank calls of one search so that each text is split into words only once.
            query_tokens, phrase, texts = lexical or (*processor.lexical_query(query), {})
            for row in results:
                parts = texts.get(row["content"])
                if parts is None and query_tokens:
                    parts = texts[row["content"]] = processor.lexical_content(row["content"])
                bonus = processor.lexical_bonus_from(
                    query_tokens, phrase, *(parts or (set(), "")), cfg["rerank_weight"],
                    cfg["rerank_phrase_weight"])
                row["score"] += bonus
                row["filter_score"] += bonus
        results.sort(key=lambda r: (r["score"], r["timestamp_epoch"], r["id"]), reverse=True)
        return results

    def _version_order(self, rows: list) -> list:
        cfg = self.cfg
        if not cfg["version_order_enabled"] or len(rows) < 2:
            return rows
        pipe = self.client.pipeline(transaction=False)
        wanted = []
        for index, row in enumerate(rows):
            if row.get("_doc"):
                if not row.get("chunk_ids"):
                    continue
                key = MEM_PREFIX + row["chunk_ids"][0]
            else:
                key = MEM_PREFIX + row["id"]
            pipe.hmget(key, "content", "embedding")
            wanted.append(index)
        vectors = {}
        for index, (text, blob) in zip(wanted, pipe.execute() if wanted else []):
            if blob is None or text is None or len(_s(text)) < cfg["version_min_chars"]:
                continue
            vector = array.array("f")
            vector.frombytes(blob[: len(blob) - len(blob) % 4])
            vectors[index] = vector

        group = {i: i for i in vectors}

        def root(i):
            while group[i] != i:
                group[i] = group[group[i]]
                i = group[i]
            return i

        order = sorted(vectors)
        for position, i in enumerate(order):
            for j in order[position + 1:]:
                if root(i) != root(j) and sum(a * b for a, b in zip(vectors[i], vectors[j])) >= cfg["version_sim_threshold"] - 1e-6:
                    group[root(j)] = root(i)

        members = {}
        for i in order:
            members.setdefault(root(i), []).append(i)
        rows = list(rows)
        number = 0
        for positions in members.values():
            if len(positions) < 2:
                continue
            number += 1
            scores = [(rows[p]["score"], rows[p]["filter_score"]) for p in positions]
            newest = sorted((rows[p] for p in positions),
                            key=lambda r: (r["timestamp_epoch"], r["id"]), reverse=True)
            for position, row, (score, filter_score) in zip(positions, newest, scores):
                row["score"], row["filter_score"], row["_version_group"] = score, filter_score, number
                rows[position] = row
        return rows

    def search(self, query, limit=None, session_id=None, since=None, until=None):
        """(normal rows, weak rows, notice about vectors or None). Writes nothing."""
        cfg = self.cfg
        query = processor.sanitize_surrogates(query or "")[: cfg["search_query_max_chars"]]
        session = processor.sanitize_surrogates(session_id) if session_id else self.default_session
        limit = cfg["search_result_limit"] if limit is None else max(1, int(limit))
        k = min(limit * 5, 100)
        time_filter = self._time_filter(since, until)

        message = None
        vector = processor.embed(query, "query", cfg["embedding_model"])
        if vector is None:
            message = processor.model_notice(cfg["embedding_model"])
        vector_rows = self._vector_search(vector, k, time_filter) if vector is not None else []
        keyword_rows = self._bm25_search(query, k, time_filter)
        max_bm25 = max((abs(r["bm25"]) for r in keyword_rows), default=0.0)

        # Every candidate with its real cosine: the source of the weak matches.
        everything = {}
        for row in vector_rows:
            everything[row["id"]] = dict(row, cos_sim=row["cos"], keyword_relevance=0.0)
        keyword_ids = {}
        for row in keyword_rows:
            relevance = processor.keyword_relevance(row["bm25"], max_bm25, cfg["bm25_min_threshold"])
            keyword_ids[row["id"]] = relevance
            if row["id"] not in everything:
                everything[row["id"]] = dict(row, cos_sim=0.0, keyword_relevance=relevance)
            else:
                everything[row["id"]]["keyword_relevance"] = relevance

        floor = cfg["vector_min_cos"]
        passing = {r["id"] for r in vector_rows if r["cos"] >= floor}
        candidates = []
        for record_id, row in everything.items():
            if record_id in passing:
                candidates.append(dict(row))
            elif record_id in keyword_ids:
                candidates.append(dict(row, cos_sim=0.0))

        parents = self._parents({r["parent_id"] for r in everything.values() if r["parent_id"]})
        lexical = (*processor.lexical_query(query), {}) if cfg["lexical_rerank_enabled"] else None
        ranked = self._rank(candidates, parents, query, session, lexical)
        ranked = [r for r in ranked if r["filter_score"] >= cfg["min_score"]]
        ranked = self._version_order(ranked)
        ratio = cfg["relative_min_score_ratio"]
        if ratio > 0 and ranked:
            cut = max(r["filter_score"] for r in ranked) * ratio
            ranked = [r for r in ranked if r["filter_score"] >= cut or "_version_group" in r]
        chosen, ranked, _moved = self._answered_choice(query, ranked, time_filter)
        shown = collapse_identical(ranked, chosen)
        # Check every row, not only the first `limit`: a row moved to the weak matches leaves its
        # place to the next row that holds the answer.
        grounded, ungrounded = self._grounding_split(query, shown)
        normal = grounded[:limit]
        cutoff = {r["id"] for r in shown[:limit]}
        ungrounded = [r for r in ungrounded if r["id"] in cutoff]

        weak = [dict(r, _weak=True) for r in ungrounded]
        wanted = min(cfg["min_results"], limit)
        if len(normal) + len(weak) < wanted and query.strip():
            pool = self._rank([dict(r) for r in everything.values()], parents, query, session, lexical)
            weak += self._weak_matches(query, normal + ungrounded, pool, wanted - len(normal) - len(weak))
        return normal, weak, message

    def _reply_tiers(self, turn_ids, time_filter: str) -> dict:
        """One search for the candidates' exchanges, in the search's own period: the [claude records of each
        turn in saved order, prefixes removed and joined, as a tier (processor.reply_tier)."""
        texts = {t: [] for t in turn_ids}
        if not texts:
            return {}
        tags = "|".join(re.sub(r"([^A-Za-z0-9_])", r"\\\1", t) for t in texts)
        query = f"@turn_id:{{{tags}}}" + (f" {time_filter}" if time_filter else "")
        fields = ("content", "owner_id", "turn_id", "timestamp_epoch")
        reply = self._ft_search(query, "RETURN", len(fields), *fields, "LIMIT", 0, 10000, "DIALECT", 2)
        found = []
        for i in range(1, len(reply) - 1, 2):
            row = _pairs(reply[i + 1])
            if _s(row.get("owner_id")) != self.cfg["owner_id"]:
                continue
            content = _s(row.get("content"))
            if content.startswith("[claude"):
                found.append((_float(row.get("timestamp_epoch")), _bare(reply[i]), _s(row.get("turn_id")), content))
        for _, _, turn, content in sorted(found):
            if turn in texts:
                texts[turn].append(processor.strip_role(content))
        return {t: processor.reply_tier("\n".join(v)) for t, v in texts.items()}

    def _answered_choice(self, query: str, rows: list, time_filter: str):
        """Spec §3.14 step 4b. ({question content: id of the representative row}, kept rows, moved rows).
        Rule 1: rows of the same question (a [user record ending with a question) are represented by the
        newest exchange of the lowest tier. Rule 2: a question identical to the search query whose exchanges
        are all of tier 3 is no basis for an answer: the rows of those exchanges leave the normal rows."""
        asked_text = (query or "").strip()
        groups = {}
        for row in rows:
            if row.get("turn_id") and processor.is_question_row(row["content"]):
                groups.setdefault(row["content"], []).append(row)
        asked = {c for c in groups if processor.strip_role(c) == asked_text}
        todo = {c: g for c, g in groups.items() if len(g) >= 2 or c in asked}
        if not todo:
            return {}, rows, []
        tiers = self._reply_tiers({r["turn_id"] for g in todo.values() for r in g}, time_filter)
        chosen, drop = {}, set()
        for content, group in todo.items():
            best = min(tiers.get(r["turn_id"], 3) for r in group)
            if content in asked:
                drop.update(r["turn_id"] for r in group if tiers.get(r["turn_id"], 3) == 3)
                if best == 3:
                    continue
            chosen[content] = max((r for r in group if tiers.get(r["turn_id"], 3) == best),
                                  key=lambda r: (r["timestamp_epoch"], r["id"]))["id"]
        return (chosen, [r for r in rows if not r.get("turn_id") or r["turn_id"] not in drop],
                [r for r in rows if r.get("turn_id") and r["turn_id"] in drop])

    def _grounding_split(self, query: str, rows: list):
        """(rows that contain what a short fact question asks about, the others).

        Spec §3.14 step 5b: a row that is only about the same topic ("猫の名前は
        モカ" for "猫の誕生日は？") moves to the weak matches. A row whose cosine is
        well above the floor stays (a paraphrase that uses other words).
        """
        if not self.cfg.get("grounding_check_enabled", True) or not rows:
            return rows, []
        terms = processor.asked_terms(query)
        if not terms:
            return rows, []
        strong = self.cfg["vector_min_cos"] + processor.GROUNDING_COS_MARGIN
        kept, moved = [], []
        for row in rows:
            if row.get("cos_sim", 0.0) >= strong or processor.is_grounded(terms, row["content"], query):
                kept.append(row)
            else:
                moved.append(row)
        return kept, moved

    def _weak_matches(self, query: str, normal: list, pool: list, count: int) -> list:
        ids = {r["id"] for r in normal}
        contents = {r["content"] for r in normal}
        eligible = [r for r in pool if r["filter_score"] >= 1e-6 and r["id"] not in ids]
        bonus = self._related_bonus(query, normal, eligible)
        eligible.sort(key=lambda r: (r["filter_score"] + bonus.get(r["id"], 0.0),
                                     r["timestamp_epoch"], r["id"]), reverse=True)
        weak = []
        for row in eligible:
            if len(weak) >= count:
                break
            if row["id"] in ids or row["content"] in contents:
                continue
            ids.add(row["id"])
            contents.add(row["content"])
            weak.append(dict(row, _weak=True))
        return weak

    def _related_bonus(self, query: str, normal: list, eligible: list) -> dict:
        weight = self.cfg["weak_related_bonus"]
        if weight <= 0:
            return {}
        seeds = {}
        for row in normal[:3]:
            if row["turn_id"] and row["turn_id"] not in seeds:
                seeds[row["turn_id"]] = processor.related_terms(row["content"])
        if len(seeds) < 2:
            return {}
        counts = {}
        for terms in seeds.values():
            for term in terms:
                counts[term] = counts.get(term, 0) + 1
        related = {t for t, n in counts.items() if n >= 2} - processor.related_terms(query)
        if not related:
            return {}
        rows = {r["id"]: r for r in [*normal, *eligible]}
        found = {record_id: related & processor.related_terms(r["content"]) for record_id, r in rows.items()}
        total = len(rows)
        frequency = {}
        for terms in found.values():
            for term in terms:
                frequency[term] = frequency.get(term, 0) + 1
        idf = {t: math.log(1 + (total - df + 0.5) / (df + 0.5))
               for t, df in frequency.items() if df <= total / 4}
        bonus = {}
        for row in eligible:
            values = sorted((idf[t] for t in found.get(row["id"], ()) if t in idf), reverse=True)[:2]
            if values:
                bonus[row["id"]] = weight * sum(values)
        return bonus

    # ── list / recall ────────────────────────────────────────────────────────

    def _scan_hashes(self, prefix: str, fields: tuple):
        """(bare id, {field: str}) of every hash under prefix (guards skipped)."""
        batch = []

        def flush():
            pipe = self.client.pipeline(transaction=False)
            for key in batch:
                pipe.hmget(key, *fields)
            for key, values in zip(batch, pipe.execute(raise_on_error=False)):
                if isinstance(values, Exception) or all(v is None for v in values):
                    continue
                yield _s(key)[len(prefix):], {f: _s(v) for f, v in zip(fields, values)}

        for key in self.client.scan_iter(match=prefix + "*", count=500):
            if _s(key).startswith(SHA_PREFIX):
                continue
            batch.append(key)
            if len(batch) >= 200:
                yield from flush()
                batch = []
        if batch:
            yield from flush()

    def list_memories(self, limit: int = 20) -> list:
        """Independent memories and parent documents, newest first."""
        owner = self.cfg["owner_id"]
        singles = []
        offset = 0
        fields = ("content", "owner_id", "parent_id", "timestamp")
        while len(singles) < limit:
            reply = self._ft_search("*", "SORTBY", "timestamp_epoch", "DESC", "RETURN", len(fields), *fields,
                                    "LIMIT", offset, PAGE_SIZE, "DIALECT", 2)
            for i in range(1, len(reply) - 1, 2):
                row = {k: _s(v) for k, v in _pairs(reply[i + 1]).items()}
                if row.get("owner_id") == owner and not row.get("parent_id"):
                    singles.append({"id": _bare(reply[i]), "content": row.get("content", ""),
                                    "timestamp": row.get("timestamp", ""), "tag": ""})
            if (len(reply) - 1) // 2 < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        documents = []
        for doc_id, row in self._scan_hashes(DOC_PREFIX, ("content", "owner_id", "timestamp", "chunk_count")):
            if row["owner_id"] == owner:
                documents.append({"id": doc_id, "content": row["content"], "timestamp": row["timestamp"],
                                  "tag": f"[doc×{row['chunk_count']}]", "_doc": True})
        merged = singles[:limit] + documents
        merged.sort(key=lambda r: (r["timestamp"], r["id"]), reverse=True)
        return merged[:limit]

    def _entries(self) -> list:
        """Parent documents, independent records and orphaned chunks of this owner."""
        owner = self.cfg["owner_id"]
        fields = ("content", "owner_id", "session_id", "turn_id", "timestamp", "timestamp_epoch")
        entries = []
        parents = set()
        for doc_id, row in self._scan_hashes(DOC_PREFIX, fields + ("chunk_count",)):
            parents.add(doc_id)
            if row["owner_id"] == owner:
                entries.append(dict(row, id=doc_id, tag=f"[doc×{row['chunk_count']}]"))
        for record_id, row in self._scan_hashes(MEM_PREFIX, fields + ("parent_id",)):
            if row["owner_id"] == owner and (not row["parent_id"] or row["parent_id"] not in parents):
                entries.append(dict(row, id=record_id, tag=""))
        entries.sort(key=lambda r: (_float(r["timestamp_epoch"]), r["id"]))
        return entries

    def recall_thread(self, turn_id: str, before: int = 2, after: int = 2, session_id: str = None):
        """('ok', rows) / ('not_found', None) / ('ambiguous', [session ids])."""
        entries = self._entries()
        targets = [e for e in entries
                   if e["turn_id"] == turn_id and (not session_id or e["session_id"] == session_id)]
        if not targets:
            return "not_found", None
        sessions = sorted({e["session_id"] for e in targets})
        if len(sessions) > 1:
            return "ambiguous", sessions
        thread = [e for e in entries if e["session_id"] == sessions[0]]
        marks = [i for i, e in enumerate(thread) if e["turn_id"] == turn_id]
        window = thread[max(0, marks[0] - before): marks[-1] + after + 1]
        return "ok", [dict(e, target=e["turn_id"] == turn_id) for e in window]

    # ── delete ───────────────────────────────────────────────────────────────

    @staticmethod
    def _guards(prefix: str, content: str, turn_id: str) -> list:
        digest = processor.sha1_hex(content)
        guards = [prefix + digest]
        if turn_id:
            guards.append(f"{prefix}{turn_id}:{digest}")
        return guards

    def _hash(self, key: str) -> dict:
        try:
            return {_s(k): v for k, v in self.client.hgetall(key).items()}
        except redis.ResponseError:
            return {}

    def _chunks_of(self, parent_id: str, parent: dict) -> list:
        listed = _s(parent.get("chunk_ids")).split()
        if listed:
            return listed
        escaped = re.sub(r"([^A-Za-z0-9_])", r"\\\1", parent_id)
        try:
            reply = self._ft_search(f"@parent_id:{{{escaped}}}", "NOCONTENT", "LIMIT", 0, 10000, "DIALECT", 2)
            found = [_bare(key) for key in reply[1:]]
            if found:
                return found
        except CONNECTION_ERRORS:
            raise
        except redis.RedisError:
            pass
        return [i for i, row in self._scan_hashes(MEM_PREFIX, ("parent_id",)) if row["parent_id"] == parent_id]

    def _delete_document(self, parent_id: str, parent: dict) -> int:
        chunks = self._chunks_of(parent_id, parent)
        guards = self._guards(DOCSHA_PREFIX, _s(parent.get("content")), _s(parent.get("turn_id")))
        pipe = self.client.pipeline(transaction=True)
        for chunk in chunks:
            pipe.delete(MEM_PREFIX + chunk)
        pipe.delete(DOC_PREFIX + parent_id)
        self._script(DEL_GUARD_IF_OWNED)(keys=guards, args=[parent_id], client=pipe)
        results = pipe.execute()
        return sum(results[: len(chunks)])

    def _delete_record(self, record_id: str, record: dict) -> None:
        guards = []
        if not _s(record.get("parent_id")):
            guards = self._guards(SHA_PREFIX, _s(record.get("content")), _s(record.get("turn_id")))
        self._script(DEL_RECORD_AND_GUARDS)(keys=[MEM_PREFIX + record_id, *guards], args=[record_id])

    def delete_memory(self, memory_id: str) -> dict:
        for prefix in (DOC_PREFIX, MEM_PREFIX):
            if memory_id.startswith(prefix):
                memory_id = memory_id[len(prefix):]
                break
        owner = self.cfg["owner_id"]
        parent = self._hash(DOC_PREFIX + memory_id)
        if parent:
            if _s(parent.get("owner_id")) == owner:
                count = self._delete_document(memory_id, parent)
                return {"status": "deleted", "id": memory_id, "chunks_deleted": count}
        else:
            record = self._hash(MEM_PREFIX + memory_id)
            if record and _s(record.get("owner_id")) == owner:
                self._delete_record(memory_id, record)
                return {"status": "deleted", "id": memory_id}
        return {"status": "not_found", "id": memory_id}

    def delete_by_session(self, session_id: str) -> dict:
        owner = self.cfg["owner_id"]
        documents = chunks = singles = 0
        for doc_id, row in list(self._scan_hashes(DOC_PREFIX, ("owner_id", "session_id"))):
            if row["owner_id"] == owner and row["session_id"] == session_id:
                parent = self._hash(DOC_PREFIX + doc_id)
                if parent:
                    chunks += self._delete_document(doc_id, parent)
                    documents += 1
        fields = ("owner_id", "session_id", "parent_id", "content", "turn_id")
        for record_id, row in list(self._scan_hashes(MEM_PREFIX, fields)):
            if row["owner_id"] == owner and row["session_id"] == session_id:
                self._delete_record(record_id, row)
                if row["parent_id"]:
                    chunks += 1
                else:
                    singles += 1
        total = documents + chunks + singles
        if not total:
            return {"status": "not_found", "session_id": session_id, "deleted": 0}
        return {"status": "deleted", "session_id": session_id, "documents_deleted": documents,
                "chunks_deleted": chunks, "singles_deleted": singles, "deleted": total}

    # ── repair ───────────────────────────────────────────────────────────────

    def repair(self) -> dict:
        self.ensure_index()
        if not self.index_ready:
            return {"status": "error", "message": self.hint("no_index")}
        owner = self.cfg["owner_id"]
        missing = []
        keys = [k for k in self.client.scan_iter(match=MEM_PREFIX + "*", count=500)
                if not _s(k).startswith(SHA_PREFIX)]
        for start in range(0, len(keys), 200):
            batch = keys[start:start + 200]
            pipe = self.client.pipeline(transaction=False)
            for key in batch:
                pipe.hmget(key, "owner_id", "content")
                pipe.hexists(key, "embedding")
            replies = pipe.execute(raise_on_error=False)
            for i, key in enumerate(batch):
                values, has_vector = replies[2 * i], replies[2 * i + 1]
                if isinstance(values, Exception) or has_vector or _s(values[0]) != owner or values[1] is None:
                    continue
                missing.append((key, _s(values[1])))

        reembedded = handled = 0
        unavailable = False
        todo = missing[:REPAIR_BATCH]
        for start in range(0, len(todo), 32):
            batch = todo[start:start + 32]
            vectors = processor.embed_many([c for _, c in batch], "passage", self.cfg["embedding_model"])
            if vectors is None:
                unavailable = True
                break
            for (key, _), vector in zip(batch, vectors):
                reembedded += int(self._script(HSET_IF_EXISTS)(keys=[key], args=["embedding", vector]))
                handled += 1
        if reembedded:
            self._rebuild_index()
        result = {"status": "ok", "message": "index ensured", "reembedded": reembedded,
                  "remaining": len(missing) - handled}
        if unavailable or processor.model_status():
            result["warning"] = "embedding_unavailable"
            result["detail"] = processor.model_notice(self.cfg["embedding_model"])
        return result


def collapse_identical(rows: list, chosen: dict = None) -> list:
    """One row per identical content, at the highest position (spec §3.14 5a).

    The ranking values stay those of that position; everything else comes from
    the newest record (for a question in `chosen`, from its representative row).
    """
    chosen = chosen or {}
    order = []
    groups = {}
    for row in rows:
        if row["content"] not in groups:
            order.append(row["content"])
            groups[row["content"]] = []
        groups[row["content"]].append(row)
    collapsed = []
    for content in order:
        group = groups[content]
        top = group[0]
        pick = [r for r in group if r["id"] == chosen.get(content)]
        newest = pick[0] if pick else max(group, key=lambda r: (r["timestamp_epoch"], r["id"]))
        if newest is top:
            collapsed.append(top)
            continue
        merged = {k: v for k, v in newest.items() if k not in _RANKING_KEYS}
        merged.update({k: top[k] for k in _RANKING_KEYS if k in top})
        collapsed.append(merged)
    return collapsed
