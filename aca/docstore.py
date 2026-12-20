"""Lazy doc store for the full corpus: metadata rows load text only on demand."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping

from .common import ROOT, read_jsonl

DOCS_DIR = ROOT / "data" / "real_agora" / "docs"


class LazyDoc(dict):
    def __init__(self, row: dict):
        super().__init__(row)
        self._loaded = False

    def __getitem__(self, key):
        if key == "text" and not self._loaded:
            super().__setitem__("text", (DOCS_DIR / self["source_file"]).read_text(encoding="utf-8", errors="replace"))
            self._loaded = True
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key == "text":
            try:
                return self[key]
            except Exception:
                return default
        return super().get(key, default)


class LazyDocs(Mapping):
    def __init__(self, out_dir, cache_size: int = 512):
        rows = read_jsonl(out_dir / "docs.jsonl")
        self.meta = {r["doc_id"]: r for r in rows}
        self.cache: OrderedDict[str, LazyDoc] = OrderedDict()
        self.cache_size = cache_size

    def __getitem__(self, doc_id):
        if doc_id in self.cache:
            self.cache.move_to_end(doc_id)
            return self.cache[doc_id]
        doc = LazyDoc(self.meta[doc_id])
        self.cache[doc_id] = doc
        if len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        return doc

    def __iter__(self):
        return iter(self.meta)

    def __len__(self):
        return len(self.meta)

    def items(self):
        for k in self.meta:
            yield k, self[k]
