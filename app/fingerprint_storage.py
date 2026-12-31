"""Copy-on-write bridge for the original JSON stores, never a trusted audit data source."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile


class JsonFiles:
    """Track the original bytes, so a failed load or another writer can't erase an older file."""

    def __init__(self, base: Path, legacy: Path | None = None):
        self.base = base
        self.legacy = legacy
        self.versions = {}
        self.blocked = set()

    def source(self, path):
        if self.legacy and not path.exists():
            return self.legacy / path.relative_to(self.base)
        return path

    def _read(self, path):
        source = self.source(path)
        if source.is_symlink() or source.is_junction():
            raise ValueError('旧记录链接未核实')
        try:
            raw = source.read_bytes()
        except FileNotFoundError:
            return None, (source, None)
        return raw, (source, hashlib.sha256(raw).digest())

    def load(self, path, key, kind):
        """Return an empty view on damage and mark that artifact read-only."""
        try:
            raw, self.versions[path] = self._read(path)
            if raw is None:
                return kind()
            def unique(pairs):
                result=dict(pairs)
                if len(result)!=len(pairs):
                    raise ValueError('重复字段')
                return result
            envelope = json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique)
            if not isinstance(envelope,dict) or envelope.get('schemaVersion',1)!=1:
                raise ValueError('版本错误')
            data = envelope[key] if key else envelope
            if not isinstance(data,kind):
                raise ValueError('集合类型错误')
            if key and not all(isinstance(item,dict) for item in (data.values() if kind is dict else data)):
                raise ValueError('记录类型错误')
            if key=='groups':
                for group in data:
                    models=group.get('models',[])
                    if not isinstance(models,list) or not all(isinstance(x,dict) for x in models):
                        raise ValueError('分组类型错误')
                    for model in models:
                        history=model.get('snapshots') or []
                        if not isinstance(history,list) or any(
                                item is not None and not isinstance(item,dict) for item in
                                [model.get('snapshot'),model.get('specificSnapshot'),*history]):
                            raise ValueError('快照类型错误')
            return data
        except (OSError,ValueError,TypeError,KeyError,RecursionError):
            self.blocked.add(path)
            return kind()

    def save(self,path,payload):
        if path in self.blocked or path not in self.versions:
            raise ValueError('旧文件损坏、来源变化或版本不受支持，已保留原件，请先恢复备份')
        tmp=None
        try:
            path.parent.mkdir(parents=True,exist_ok=True)
            blob=json.dumps(payload,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8')
            # The same local SQLite write lock also serializes two Bench processes.
            with closing(sqlite3.connect((self.legacy or self.base)/'service-audit.sqlite3',timeout=10)) as db,db:
                db.execute('BEGIN IMMEDIATE')
                if self._read(path)[1]!=self.versions[path]:
                    raise ValueError('记录已被其他窗口更新，请重新打开后再保存，未覆盖原件')
                with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.'+path.name+'-',delete=False) as out:
                    tmp=Path(out.name)
                    out.write(blob)
                    out.flush()
                    os.fsync(out.fileno())
                if self._read(path)[1]!=self.versions[path]:
                    raise ValueError('检测到并行修改，已中止写入')
                tmp.replace(path)
                tmp=None
                self.versions[path]=(path,hashlib.sha256(blob).digest())
        except (OSError,sqlite3.Error) as exc:
            raise ValueError('本地记录未能保存，原文件已保留') from exc
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
