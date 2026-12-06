"""Section-aware chunking that never splits a code example.

Rules
- chunks never cross a heading: every chunk belongs to exactly one section
- blocks are packed in order up to `target_chars`
- a code block is atomic: it goes whole into one chunk, even if it is larger than the
  limit (it then becomes its own chunk)
- a short lead-in sentence ending in ':' ("Here is an example Pod:") travels with the
  code block that follows it
- an over-long text block (not code) is split on line / sentence boundaries
- each chunk's indexed text starts with a context header (page title + section path),
  which helps both BM25 and dense retrieval
"""

import hashlib
import re
from dataclasses import dataclass

from demorag.scraper.cleaner import Block, Page, Section

# Bump when the chunking logic changes, so indexing rebuilds pages whose content did not change.
CHUNKER_VERSION = "2"


@dataclass
class Chunk:
    id: str
    text: str  # text that is embedded / BM25-indexed (header + body)
    body: str  # body only, used in the LLM context
    metadata: dict


def render_block(b: Block) -> str:
    if b.type == "code":
        cap = f"File: {b.caption}\n" if b.caption else ""
        return f"{cap}```{b.language or ''}\n{b.text}\n```"
    if b.type == "note":
        return b.text
    return b.text


_SENT = re.compile(r"(?<=[.!?])\s+")


def _split_long_text(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    units = text.split("\n") if "\n" in text else _SENT.split(text)
    out, cur = [], ""
    for u in units:
        sep = "\n" if "\n" in text else " "
        if cur and len(cur) + len(u) + 1 > max_chars:
            out.append(cur)
            cur = u
        else:
            cur = f"{cur}{sep}{u}" if cur else u
    if cur:
        out.append(cur)
    # a single unit may still be too long (e.g. one huge sentence): hard-wrap it
    final = []
    for piece in out:
        while len(piece) > max_chars:
            final.append(piece[:max_chars])
            piece = piece[max_chars:]
        final.append(piece)
    return final


def _chunk_id(url: str, anchor: str, idx: int, body: str) -> str:
    h = hashlib.sha256(f"{url}|{anchor}|{idx}|{body}".encode("utf-8")).hexdigest()
    return h[:32]


def chunk_section(section: Section, target: int, max_chars: int) -> list[list[Block]]:
    groups: list[list[Block]] = []
    cur: list[Block] = []
    size = 0

    def flush():
        """Close the current chunk. A short lead-in ending in ':' ("...as follows:")
        is moved to the next chunk so it stays with the block it introduces."""
        nonlocal cur, size
        carry = None
        if len(cur) > 1 and cur[-1].type in ("text", "list") and cur[-1].text.rstrip().endswith(":") \
                and len(cur[-1].text) < 400:
            carry = cur.pop()
        if cur:
            groups.append(cur)
        cur, size = ([carry], len(carry.text)) if carry else ([], 0)

    for b in section.blocks:
        rendered = render_block(b)
        n = len(rendered)
        if b.type == "code":  # atomic: never split
            if size + n > target and cur:
                flush()
            cur.append(b)
            size += n
            continue
        pieces = _split_long_text(rendered, max_chars) if n > max_chars else [rendered]
        for p in pieces:
            if size + len(p) > target and cur:
                flush()
            cur.append(Block(type=b.type, text=p) if len(pieces) > 1 else b)
            size += len(p)
    if cur:
        groups.append(cur)

    # merge a tiny trailing chunk into the previous one when it fits
    if len(groups) > 1:
        last_len = sum(len(render_block(b)) for b in groups[-1])
        prev_len = sum(len(render_block(b)) for b in groups[-2])
        if last_len < 300 and prev_len + last_len <= max_chars:
            groups[-2].extend(groups.pop())
    return groups


def index_hash(page: Page, target_chars: int, max_chars: int, embed_model: str = "") -> str:
    """Fingerprint of everything that determines a page's chunks and vectors."""
    key = f"{page.content_hash}|{CHUNKER_VERSION}|{target_chars}|{max_chars}|{embed_model}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def chunk_page(page: Page, target_chars: int = 1600, max_chars: int = 2400, embed_model: str = "") -> list[Chunk]:
    chunks: list[Chunk] = []
    fingerprint = index_hash(page, target_chars, max_chars, embed_model)
    for section in page.sections:
        groups = chunk_section(section, target_chars, max_chars)
        for idx, group in enumerate(groups):
            body = "\n\n".join(render_block(b) for b in group)
            path = " > ".join(section.path)
            text = f"{page.title}\nSection: {path}\n\n{body}"
            anchor = section.anchor
            source_url = f"{page.url}#{anchor}" if anchor else page.url
            chunks.append(
                Chunk(
                    id=_chunk_id(page.url, anchor, idx, body),
                    text=text,
                    body=body,
                    metadata={
                        "url": page.url,
                        "page_title": page.title,
                        "section": section.heading,
                        "section_path": path,
                        "anchor": anchor,
                        "source_url": source_url,
                        "chunk_index": idx,
                        "has_code": any(b.type == "code" for b in group),
                        "page_hash": fingerprint,
                    },
                )
            )
    return chunks
