"""Local, read-only inspection and verified snapshots of Codex session data."""
from __future__ import annotations
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections import Counter
from contextlib import contextmanager, closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

SESSION_DIRS = ('sessions', 'archived_sessions')
INDEX_FILES = ('session_index.jsonl', 'history.jsonl')
DB_PATTERN = re.compile(r'^(?:state|logs|thread_history)_\d+\.sqlite$')
MANIFEST = 'manifest.json'


def discover() -> list[Path]:
    candidates = [os.environ.get('CODEX_HOME'), Path.home() / '.codex']
    if os.name == 'nt':
        candidates.extend([os.environ.get('USERPROFILE') and Path(os.environ['USERPROFILE']) / '.codex'])
    result = []
    for value in candidates:
        if value:
            p = Path(value).expanduser().resolve()
            if p.is_dir() and p not in result:
                result.append(p)
    return result


def is_link(p: Path) -> bool:
    return p.is_symlink() or getattr(p, 'is_junction', lambda: False)()


def session_files(root: Path):
    for name in SESSION_DIRS:
        base = root / name
        if not base.is_dir() or is_link(base):
            continue
        for folder, dirs, files in os.walk(base, followlinks=False):
            dirs[:] = [d for d in dirs if not is_link(Path(folder) / d)]
            for name in sorted(files):
                p = Path(folder) / name
                if p.is_file() and not is_link(p) and name.startswith('rollout-') and name.endswith(('.jsonl', '.jsonl.zst')):
                    yield p


@contextmanager
def open_rollout(path: Path):
    if path.name.endswith('.zst'):
        import zstandard
        with path.open('rb') as raw, zstandard.ZstdDecompressor().stream_reader(raw) as stream, io.TextIOWrapper(stream, encoding='utf-8', errors='replace') as text:
            yield text
    else:
        with path.open(encoding='utf-8', errors='replace') as text:
            yield text


@dataclass
class Message:
    role: str
    text: str
    timestamp: str = ''


@dataclass
class Session:
    path: Path
    id: str = ''
    title: str = ''
    cwd: str = ''
    timestamp: str = ''
    messages: list[Message] = field(default_factory=list)
    errors: int = 0
    issue: str = ''
    has_messages: bool = False
    records: int = 0
    size: int = 0
    skipped: int = 0
    partial: bool = False
    metadata_only: bool = False
    kinds: dict = field(default_factory=dict)
    query_hit: bool = False
    service: bool = False
    compactions: int = 0
    opaque_compactions: int = 0
    checkpoint_messages: list[Message] = field(default_factory=list)
    checkpoint_at: str = ''
    checkpoint_partial: bool = False
    has_checkpoint: bool = False
    @property
    def status(self):
        if self.issue: return self.issue
        if self.metadata_only: return 'Missing rollout file'
        if self.partial or self.skipped or self.checkpoint_partial: return 'Partial preview'
        if self.errors: return f'{self.errors} malformed records'
        if self.service: return 'Internal review'
        if self.messages or self.has_messages: return 'OK'
        if self.checkpoint_messages or self.has_checkpoint: return 'Compacted history'
        if self.compactions: return 'Compaction without readable text'
        return 'Metadata only' if self.records else 'No readable messages'



def text_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    return '\n'.join(x['text'] for x in content if isinstance(x, dict) and isinstance(x.get('text'), str))


MAX_RECORD = 8 * 1024 * 1024
MAX_TEXT = 8 * 1024 * 1024


def review_prompt(body):
    return body.lstrip().casefold().startswith('the following is the codex agent history')


def clean_message(body):
    # Codex inserts these messages in the user role; they are not user prompts.
    body = body.strip()
    if review_prompt(body): return ''
    for tag in ('environment_context', 'permissions instructions', 'collaboration_mode', 'user_instructions', 'developer_instructions', 'system_instructions'):
        body = re.sub(r'<'+re.escape(tag)+r'(?:\s[^>]*)?>.*?</'+re.escape(tag)+r'>', '', body, flags=re.S|re.I).strip()
    if body.startswith(('<environment_context>', '# AGENTS.md instructions', '<permissions instructions>', '<user_instructions>', '<collaboration_mode>')):
        return ''
    return body


def bounded_lines(f):
    while True:
        line = f.readline(MAX_RECORD + 1)
        if not line:
            break
        if len(line) > MAX_RECORD:
            while line and not line.endswith('\n'):
                line = f.readline(MAX_RECORD + 1)
            yield None
        else:
            yield line


def parse_session(path: Path, preview=False, query='', progress=None) -> Session:
    result = Session(path, title=path.name)
    fallback = []; counts = Counter(); total_text = 0; real_user = False; review_seen = False; checkpoint_title = ''
    try:
        result.size = path.stat().st_size
        if result.size == 0:
            result.issue = 'Empty file (0 bytes)'
            return result
        with open_rollout(path) as f:
            for line in bounded_lines(f):
                if line is None:
                    result.skipped += 1
                    continue
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line)
                    if not isinstance(rec, dict) or not isinstance(rec.get('payload'), dict):
                        raise ValueError('Unexpected record')
                except (ValueError, TypeError):
                    result.errors += 1
                    continue
                p = rec['payload']; kind = rec.get('type'); stamp = str(rec.get('timestamp') or '')
                result.records += 1
                counts[str(kind)+':'+str(p.get('type',''))] += 1
                if kind == 'session_meta':
                    result.id = str(p.get('id') or p.get('session_id') or '')
                    result.cwd = str(p.get('cwd') or '')
                    result.timestamp = str(p.get('timestamp') or stamp)
                if kind == 'compacted' or (kind == 'response_item' and p.get('type') in ('compaction', 'context_compaction')):
                    result.compactions += 1
                    if p.get('encrypted_content'): result.opaque_compactions += 1
                    history = p.get('replacement_history')
                    if isinstance(history, list):
                        recovered = []; recovered_size = 0; limited = False; recovered_title = ''
                        for item in history:
                            if not isinstance(item, dict): continue
                            if item.get('type') in ('compaction', 'context_compaction') and item.get('encrypted_content'):
                                result.opaque_compactions += 1
                            if item.get('type') != 'message' or item.get('role') not in ('user','assistant'): continue
                            r = item['role']; text = text_content(item.get('content'))
                            if r == 'user' and review_prompt(text): review_seen = True
                            text = clean_message(text) if r == 'user' else text.strip()
                            if not text: continue
                            if r == 'user':
                                real_user = True
                                if not recovered_title: recovered_title = ' '.join(text.split())[:130]
                            if query and query in text.casefold(): result.query_hit = True
                            if recovered_size + len(text) <= MAX_TEXT:
                                recovered.append(Message(r,text,'')); recovered_size += len(text)
                            else: limited = True
                        # Keep the latest checkpoint containing readable text; do not
                        # combine overlapping histories into a fabricated transcript.
                        if recovered:
                            result.checkpoint_messages = recovered
                            result.checkpoint_at = stamp
                            result.checkpoint_partial = limited
                            checkpoint_title = recovered_title
                    elif kind == 'compacted' and isinstance(p.get('message'),str) and p['message'].strip():
                        summary = p['message'].strip()
                        if query and query in summary.casefold(): result.query_hit = True
                        if not result.checkpoint_messages:
                            result.checkpoint_messages = [Message('summary', summary[:MAX_TEXT], '')]
                            result.checkpoint_at = stamp
                            result.checkpoint_partial = len(summary) > MAX_TEXT
                role = ''; body = ''; event = False
                if kind == 'response_item' and p.get('type') == 'message' and p.get('role') in ('user', 'assistant'):
                    role = p['role']; body = text_content(p.get('content'))
                elif kind == 'event_msg' and p.get('type') in ('user_message', 'agent_message') and isinstance(p.get('message'), str):
                    role = 'user' if p['type'] == 'user_message' else 'assistant'; body = p['message']; event = True
                if role:
                    if role == 'user' and review_prompt(body): review_seen = True
                    body = clean_message(body) if role == 'user' else body.strip()
                    if body:
                        if role == 'user': real_user = True
                        if role == 'user' and result.title == path.name:
                            result.title = ' '.join(body.split())[:130]
                        if query and query in body.casefold():
                            result.query_hit = True
                        if total_text + len(body) <= MAX_TEXT:
                            (fallback if event else result.messages).append(Message(role,body,stamp))
                            total_text += len(body)
                        else:
                            result.partial = True
                        if preview and role == 'user':
                            break
    except Exception as e:
        result.issue = f'{type(e).__name__}: {e}'
    # Event messages commonly mirror response items. Preserve unmatched events
    # (including when a session contains only one kind of record).
    remaining = Counter((m.role,m.text) for m in result.messages)
    for m in fallback:
        key = (m.role,m.text)
        if remaining[key]: remaining[key] -= 1
        else: result.messages.append(m)
    if fallback and result.messages and all(m.timestamp for m in result.messages):
        result.messages.sort(key=lambda m:m.timestamp)
    result.service = review_seen and not real_user
    if result.service:
        result.title = 'Internal Codex review'
    elif result.title == path.name and checkpoint_title:
        result.title = checkpoint_title
    result.kinds = dict(counts)
    return result


def sqlite_threads(root: Path):
    rows = {}
    for db in sorted(root.glob('state_*.sqlite'), key=lambda p:p.stat().st_mtime):
        if is_link(db): continue
        try:
            with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as conn:
                conn.row_factory = sqlite3.Row
                cols = {r[1] for r in conn.execute('PRAGMA table_info(threads)')}
                if 'id' not in cols: continue
                fields = [k for k in ('id','title','cwd','rollout_path','created_at','updated_at') if k in cols]
                for row in conn.execute('SELECT '+','.join(fields)+' FROM threads'):
                    rows[str(row['id'])] = dict(row)
        except (sqlite3.Error,OSError):
            continue
    return rows


def date_text(value):
    if not value: return ''
    try:
        if isinstance(value,(int,float)) or str(value).isdigit():
            n=float(value); n=n/1000 if n>1e11 else n
            return datetime.fromtimestamp(n,timezone.utc).isoformat()
        return str(value)
    except (ValueError,OverflowError,OSError): return str(value)


def apply_metadata(s, titles, threads):
    if not s.id:
        match=re.search(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',s.path.name,re.I)
        if match: s.id=match.group()
    row=threads.get(s.id,{})
    candidates = (titles.get(s.id), row.get('title'))
    for candidate in candidates:
        if candidate and review_prompt(str(candidate)):
            if s.metadata_only: s.service = True
            continue
        if candidate and clean_message(str(candidate)) and not s.service:
            s.title = ' '.join(clean_message(str(candidate)).split())[:180]
            break
    if s.service: s.title = 'Internal Codex review' 
    s.cwd=s.cwd or str(row.get('cwd') or '')
    s.timestamp=s.timestamp or date_text(row.get('created_at') or row.get('updated_at'))
    return s


def index_titles(root: Path) -> dict[str, str]:
    titles = {}
    path = root / 'session_index.jsonl'
    if path.is_file() and not is_link(path):
        try:
            with path.open(encoding='utf-8', errors='replace') as f:
                for line in f:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and row.get('id') and row.get('thread_name'):
                            titles[str(row['id'])] = str(row['thread_name'])
                    except ValueError:
                        pass
        except OSError:
            pass
    return titles


def scan(root: Path, query: str = '', progress=None) -> list[Session]:
    titles = index_titles(root); threads = sqlite_threads(root)
    out = []; seen = set(); q = query.casefold().strip()
    paths = list(session_files(root))
    for i,path in enumerate(paths,1):
        if progress: progress('scan',i,len(paths),path.name)
        s = apply_metadata(parse_session(path, preview=not q, query=q),titles,threads)
        if s.id: seen.add(s.id)
        if not q or s.query_hit or any(q in v.casefold() for v in (s.title, s.cwd, s.id, str(s.path))) or any(q in m.text.casefold() for m in s.messages):
            s.has_messages = bool(s.messages) or s.has_messages
            s.messages.clear()
            # Keep status without retaining all checkpoint text in the scan list.
            if s.checkpoint_messages:
                s.has_checkpoint = True
                s.checkpoint_messages.clear()
            out.append(s)
    for sid,row in threads.items():
        if sid in seen: continue
        # Never follow stale or external paths from a database automatically.
        s=Session(root/'sessions'/'(missing rollout)',id=sid,title=sid,metadata_only=True)
        apply_metadata(s,titles,threads)
        if not q or any(q in v.casefold() for v in (s.title,s.cwd,s.id)): out.append(s)
    return sorted(out, key=lambda s: (s.timestamp, str(s.path)), reverse=True)


def export_session(s: Session, dest: Path, kind: str):
    from dataclasses import asdict
    if kind == 'json':
        body = json.dumps({**asdict(s), 'path': str(s.path)}, ensure_ascii=False, indent=2)
    elif kind == 'md':
        body = f'# {s.title}\n\nSession: {s.id}\n\nStatus: {s.status}\n\n' + '\n\n'.join(f'## {m.role} — {m.timestamp}\n\n{m.text}' for m in s.messages)
        if s.checkpoint_messages:
            body += '\n\n# Compaction checkpoint (partial context, not original transcript)\n\nCheckpoint recorded: '+s.checkpoint_at+'\n\n' + '\n\n'.join(f'## {m.role}\n\n{m.text}' for m in s.checkpoint_messages)
        if s.opaque_compactions:
            body += f'\n\nEncrypted compaction items not decoded: {s.opaque_compactions}.'
    else:
        raise ValueError('Unknown export format')
    with dest.open('x', encoding='utf-8') as f:
        f.write(body)


def digest(p: Path, on_chunk=None) -> str:
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
            if on_chunk: on_chunk(len(chunk))
    return h.hexdigest()


def safe_relative(name: str) -> Path:
    if not isinstance(name, str) or '\\' in name or ':' in name or '\x00' in name:
        raise ValueError('Unsafe manifest path')
    p = Path(name)
    if p.is_absolute() or not p.parts or any(x in ('.', '..') for x in name.split('/')):
        raise ValueError('Unsafe manifest path')
    return p


def allowed(rel: Path) -> bool:
    return (len(rel.parts) > 1 and rel.parts[0] in SESSION_DIRS and rel.name.startswith('rollout-') and rel.name.endswith(('.jsonl', '.jsonl.zst'))) or (len(rel.parts) == 1 and (rel.name in INDEX_FILES or bool(DB_PATTERN.fullmatch(rel.name))))


def check_no_links(root: Path, rel: Path):
    p = root
    for part in rel.parts:
        p = p / part
        if is_link(p):
            raise ValueError(f'Linked path refused: {p}')
    return p


def snapshot(root: Path, destination: Path, progress=None) -> Path:
    root = root.resolve(); destination = destination.resolve()
    if not root.is_dir():
        raise ValueError('Codex directory does not exist')
    if destination == root or root in destination.parents:
        raise ValueError('Backup destination must be outside Codex home')
    files = list(session_files(root)) + [p for p in root.iterdir() if p.is_file() and not is_link(p) and (p.name in INDEX_FILES or DB_PATTERN.fullmatch(p.name))]
    if not files:
        raise ValueError('No supported session data found')
    destination.mkdir(parents=True, exist_ok=True)
    total = sum(p.stat().st_size for p in files)
    if shutil.disk_usage(destination).free < total:
        raise OSError(f'Not enough free space: need at least {total:,} bytes')
    copied = 0
    temp = Path(tempfile.mkdtemp(prefix='.crm-incomplete-', dir=destination))
    entries = []
    try:
        for src in files:
            if progress: progress('copy',copied,total,src.name)
            rel = src.relative_to(root)
            check_no_links(root, rel)
            dst = temp / rel; dst.parent.mkdir(parents=True, exist_ok=True)
            if DB_PATTERN.fullmatch(src.name) and len(rel.parts) == 1:
                with closing(sqlite3.connect(src.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as source, closing(sqlite3.connect(dst)) as target:
                    source.backup(target, pages=128, sleep=0.05)
                    if target.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                        raise ValueError(f'SQLite integrity check failed: {src.name}')
            else:
                before = src.stat()
                h=hashlib.sha256()
                with src.open('rb') as source, dst.open('xb') as target:
                    while chunk := source.read(4*1024*1024):
                        target.write(chunk); h.update(chunk); copied += len(chunk)
                        if progress: progress('copy',copied,total,src.name)
                after = src.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or dst.stat().st_size != before.st_size:
                    raise ValueError(f'Source changed during copy: {src.name}; close Codex and retry')
            if DB_PATTERN.fullmatch(src.name) and len(rel.parts) == 1:
                copied += src.stat().st_size; checksum = digest(dst)
            else: checksum = h.hexdigest()
            entries.append({'path': rel.as_posix(), 'size': dst.stat().st_size, 'sha256': checksum})
        manifest = {'format': 1, 'created_utc': datetime.now(timezone.utc).isoformat(), 'files': entries}
        (temp / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding='utf-8')
        verify(temp, progress)
        name = 'codex-backup-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%fZ')
        target = destination / name
        if target.exists():
            raise FileExistsError(target)
        temp.rename(target)
        return target
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def verify(backup: Path, progress=None) -> list[Path]:
    manifest_path = check_no_links(backup, Path(MANIFEST))
    data = json.loads(manifest_path.read_text(encoding='utf-8'))
    if data.get('format') != 1 or not isinstance(data.get('files'), list) or not data['files']:
        raise ValueError('Unsupported or empty manifest')
    found = []; seen = set(); verified = 0
    total = sum(max(0,int(entry['size'])) for entry in data['files'])
    for i,entry in enumerate(data['files'],1):
        if progress: progress('verify',verified,total,entry['path'])
        rel = safe_relative(entry['path'])
        key = rel.as_posix().casefold()
        if not allowed(rel) or key in seen:
            raise ValueError(f'Unexpected or duplicate entry: {rel}')
        seen.add(key)
        p = check_no_links(backup, rel)
        def chunk_done(n):
            nonlocal verified
            verified += n
            if progress: progress('verify',verified,total,entry['path'])
        if not p.is_file() or p.stat().st_size != entry['size'] or digest(p, chunk_done) != entry['sha256']:
            raise ValueError(f'Integrity check failed: {rel}')
        found.append(rel)
    return found


def restore(backup: Path, destination: Path) -> Path:
    backup = backup.resolve(); destination = destination.absolute()
    if destination.exists() or is_link(destination):
        raise FileExistsError('Restore requires a new, nonexistent directory')
    if backup in destination.resolve().parents:
        raise ValueError('Restore destination cannot be inside the backup')
    rels = verify(backup)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Reserve the destination atomically; never overwrite an existing directory.
    destination.mkdir(exist_ok=False)
    try:
        for rel in rels:
            src = check_no_links(backup, rel)
            dst = destination / rel; dst.parent.mkdir(parents=True, exist_ok=True)
            with dst.open('xb') as f, src.open('rb') as source:
                shutil.copyfileobj(source, f)
            if digest(dst) != digest(src):
                raise ValueError(f'Copy verification failed: {rel}')
        verify(backup)
        return destination
    except Exception:
        # Preserve partial output for inspection rather than delete user data.
        raise RuntimeError(f'Restore incomplete; inspect or remove new directory manually: {destination}')
