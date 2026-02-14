# index_scenarios.py
# Usage:
#   python index_scenarios.py --dir ./senarios --index hamster-embeddings --namespace default
#
# Env:
#   OPENAI_API_KEY, PINECONE_API_KEY, (optional) PINECONE_NAMESPACE
#
from __future__ import annotations

import argparse
import hashlib
import os
from dataclasses import dataclass
from typing import Any, Optional

from openai import OpenAI
from pydantic import BaseModel, Field
from pinecone import Pinecone


# -----------------------------
# Config
# -----------------------------
DEFAULT_EMBED_MODEL = "text-embedding-3-small"
DEFAULT_META_MODEL = "gpt-4o-mini"
META_VERSION = "v1"  # bump when you change schema/behavior


# -----------------------------
# Structured output schema
# -----------------------------
class Section(BaseModel):
    name: str = Field(..., description="章の短い名前")
    start_line: int = Field(..., ge=1, description="開始行(1-index)")
    end_line: int = Field(..., ge=1, description="終了行(1-index, inclusive)")
    summary: str = Field(..., description="章の内容要約(1-2文)")


class DocMeta(BaseModel):
    semantic_title: str = Field(..., description="内容を素直に表す意味タイトル(10-20字程度)")
    sections: list[Section] = Field(..., description="章リスト（行番号で範囲指定）")


# -----------------------------
# Helpers
# -----------------------------
def read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def normalize_lines(text: str) -> list[str]:
    # 1行=1センテンス前提。空行は落とす
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def is_meaningful(txt: str) -> bool:
    t = (txt or "").strip()
    if not t:
        return False
    if t.startswith("http") or t.startswith("---"):
        return False
    if len(t.replace("　", "").replace("\n", "")) < 5:
        return False
    return True


@dataclass
class Chunk:
    text: str
    line_start: int
    line_end: int
    chunk_idx: int


def split_to_line_chunks(
    lines: list[str],
    max_lines: int = 5,
    max_bytes: int = 3500,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    buf: list[str] = []
    buf_start = 1
    idx = 0

    def flush(buf_lines: list[str], start: int, end: int):
        nonlocal idx
        txt = "\n".join(buf_lines).strip()
        if not txt:
            return
        idx += 1
        chunks.append(Chunk(text=txt, line_start=start, line_end=end, chunk_idx=idx))

    for i, line in enumerate(lines, start=1):
        if not buf:
            buf_start = i

        trial = ("\n".join(buf + [line])).encode("utf-8")
        if buf and (len(trial) > max_bytes or len(buf) >= max_lines):
            flush(buf, buf_start, i - 1)
            buf = []
            buf_start = i

        buf.append(line)

        if len(buf) >= max_lines:
            flush(buf, buf_start, i)
            buf = []

    if buf:
        flush(buf, buf_start, len(lines))

    return chunks


def clip_lines_for_meta(lines: list[str], max_lines: int = 260) -> list[str]:
    return lines[:max_lines]


def build_meta_prompt(filename: str, clipped_lines: list[str]) -> str:
    numbered = "\n".join([f"{i+1:04d}: {ln}" for i, ln in enumerate(clipped_lines)])
    return (
        "あなたは日本語の動画シナリオ編集者です。\n"
        "次のテキストは『1行=だいたい1センテンス』です。\n"
        "行番号を使って、視聴者にとって自然な章立てを作ってください。\n\n"
        "要件:\n"
        "- semantic_title: 内容を素直に表す意味タイトル（YouTubeの釣りタイトルではなく中身寄り）\n"
        "- sections: 3〜8章程度\n"
        "- 各章は start_line/end_line（inclusive）で範囲指定\n"
        "- 章名は短く、summaryは1〜2文\n"
        "- 行番号は提供された範囲内で矛盾なく\n\n"
        f"ファイル名: {filename}\n"
        "本文（行番号つき）:\n"
        f"{numbered}\n"
    )


def generate_doc_meta(client: OpenAI, filename: str, lines: list[str]) -> DocMeta:
    clipped = clip_lines_for_meta(lines, max_lines=260)
    prompt = build_meta_prompt(filename, clipped)

    resp = client.responses.parse(
        model=DEFAULT_META_MODEL,
        input=[
            {"role": "system", "content": "Return structured JSON only."},
            {"role": "user", "content": prompt},
        ],
        text_format=DocMeta,
    )
    return resp.output_parsed


def pick_section_for_chunk(meta: DocMeta, line_start: int, line_end: int) -> Optional[Section]:
    best = None
    best_overlap = 0
    for s in meta.sections:
        overlap = max(0, min(line_end, s.end_line) - max(line_start, s.start_line) + 1)
        if overlap > best_overlap:
            best_overlap = overlap
            best = s
    return best


def stable_id(filename: str, chunk_idx: int, meta_version: str) -> str:
    raw = f"{filename}::{chunk_idx}::{meta_version}".encode("utf-8")
    return hashlib.md5(raw).hexdigest()


def batched(seq: list[Any], n: int) -> list[list[Any]]:
    return [seq[i : i + n] for i in range(0, len(seq), n)]


# -----------------------------
# Main
# -----------------------------
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="./senarios")
    ap.add_argument("--index", default="hamster-embeddings")
    ap.add_argument("--namespace", default=None)
    ap.add_argument("--embed_model", default=DEFAULT_EMBED_MODEL)
    ap.add_argument("--max_lines", type=int, default=5)
    ap.add_argument("--min_bytes", type=int, default=80)
    ap.add_argument("--max_bytes", type=int, default=3500)
    ap.add_argument("--embed_batch", type=int, default=96)
    ap.add_argument("--upsert_batch", type=int, default=100)
    ap.add_argument("--dry_run", action="store_true")
    args = ap.parse_args()

    namespace = args.namespace or os.getenv("PINECONE_NAMESPACE") or "default"
    print(f"📦 Using Pinecone namespace: {namespace}")

    openai_key = os.getenv("OPENAI_API_KEY")
    pinecone_key = os.getenv("PINECONE_API_KEY")
    if not openai_key:
        raise RuntimeError("OPENAI_API_KEY is missing")
    if not pinecone_key:
        raise RuntimeError("PINECONE_API_KEY is missing")

    client = OpenAI(api_key=openai_key)
    pc = Pinecone(api_key=pinecone_key)
    index = pc.Index(args.index)

    all_chunks: list[tuple[str, Chunk, dict[str, Any]]] = []
    # (filename, chunk, doc_meta_dict)

    for filename in sorted(os.listdir(args.dir)):
        if not filename.endswith(".txt"):
            continue

        path = os.path.join(args.dir, filename)
        text = read_text(path)
        lines = normalize_lines(text)
        if not lines:
            continue

        meta = generate_doc_meta(client, filename, lines)
        meta_dict = meta.model_dump()

        chunks = split_to_line_chunks(lines, max_lines=args.max_lines, max_bytes=args.max_bytes)

        for c in chunks:
            if not is_meaningful(c.text):
                continue
            b = len(c.text.encode("utf-8"))
            if b < args.min_bytes or b > args.max_bytes:
                continue
            all_chunks.append((filename, c, meta_dict))

    print(f"Chunks prepared: {len(all_chunks)}")

    if args.dry_run:
        if all_chunks:
            fn, c, md = all_chunks[0]
            print("---- sample ----")
            print("file:", fn)
            print("chunk_idx:", c.chunk_idx, "lines:", c.line_start, "-", c.line_end)
            print("semantic_title:", md.get("semantic_title"))
            print("text:\n", c.text)
        return

    texts = [c.text for _, c, _ in all_chunks]
    embeddings: list[list[float]] = []

    for batch in batched(texts, args.embed_batch):
        res = client.embeddings.create(model=args.embed_model, input=batch)
        embeddings.extend([d.embedding for d in res.data])

    assert len(embeddings) == len(all_chunks)

    vectors = []
    for (fn, c, md), emb in zip(all_chunks, embeddings):
        meta_obj = DocMeta(**md)
        sec = pick_section_for_chunk(meta_obj, c.line_start, c.line_end)

        meta_out = {
            "text": c.text,
            "filename": fn,
            "chunk_idx": c.chunk_idx,
            "line_start": c.line_start,
            "line_end": c.line_end,
            "semantic_title": md.get("semantic_title", ""),
            "section_name": sec.name if sec else "",
            "section_summary": sec.summary if sec else "",
            "meta_version": META_VERSION,
        }

        vid = stable_id(fn, c.chunk_idx, META_VERSION)
        vectors.append((vid, emb, meta_out))

    for i in range(0, len(vectors), args.upsert_batch):
        batch = vectors[i : i + args.upsert_batch]
        index.upsert(vectors=batch, namespace=namespace)
        print(f"✅ Upserted {i}..{i+len(batch)-1}")

    print("✅ Done")


if __name__ == "__main__":
    main()