#!/usr/bin/env python3
#: role: lib
"""Stdlib-only Markdown rendering and page layout for board tickets."""
from __future__ import annotations

import re
from html import escape
from pathlib import Path


_HEADER_RE = re.compile(r'^([A-Za-z][A-Za-z0-9_-]*):\s*(.*)$')
_FENCE_RE = re.compile(r'^\s*(`{3,})\s*(.*)$')
_FENCE_LANG_ALLOW_RE = re.compile(r'[^A-Za-z0-9_+-]')
_HEADING_RE = re.compile(r'^(#{1,4})\s+(.*)$')
_HR_RE = re.compile(r'^\s*(?:-{3,}|\*{3,})\s*$')
_UL_RE = re.compile(r'^(\s*)[-*]\s+(.*)$')
_OL_RE = re.compile(r'^(\s*)(\d+)\.\s+(.*)$')
_TABLE_SEP_RE = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$')
_TABLE_SEP_SINGLE_RE = re.compile(r'^\s*\|\s*:?-{3,}:?\s*\|\s*$')
_INLINE_CODE_RE = re.compile(r'`([^`]+)`')
_BOLD_RE = re.compile(r'\*\*([^*\n]+)\*\*')
_LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)\s]+)\)')


def _render_inline_markdown(text: str) -> str:
    """Escape raw HTML and render inline code, bold, and safe links."""
    if '`' not in text:
        return _render_inline_plain(text)
    sentinel = '\x00'
    while sentinel in text:
        sentinel += '\x00'
    code_spans: list[tuple[str, str]] = []

    def _stash_code(match: re.Match[str]) -> str:
        token = f'{sentinel}CODE{len(code_spans)}{sentinel}'
        code_spans.append((token, f'<code>{escape(match.group(1), quote=True)}</code>'))
        return token

    stashed = _INLINE_CODE_RE.sub(_stash_code, text)
    if not code_spans:
        return _render_inline_plain(text)
    rendered = _render_inline_plain(stashed, forbidden_url_token=sentinel)
    for token, code_html in code_spans:
        rendered = rendered.replace(token, code_html, 1)
    return rendered


def _render_inline_plain(text: str, *, forbidden_url_token: str = '') -> str:
    escaped = escape(text, quote=True)
    escaped = _BOLD_RE.sub(r'<strong>\1</strong>', escaped)

    def _replace_link(match: re.Match[str]) -> str:
        label, url = match.group(1), match.group(2)
        if forbidden_url_token and forbidden_url_token in url:
            return match.group(0)
        if url.startswith(('http://', 'https://', '/')):
            return f'<a href="{url}" target="_blank" rel="noopener">{label}</a>'
        return match.group(0)

    return _LINK_RE.sub(_replace_link, escaped)


def _is_table_start(lines: list[str], idx: int) -> bool:
    if idx + 1 >= len(lines) or '|' not in lines[idx]:
        return False
    sep = lines[idx + 1]
    return bool(_TABLE_SEP_RE.match(sep) or _TABLE_SEP_SINGLE_RE.match(sep))


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith('|'):
        stripped = stripped[1:]
    if stripped.endswith('|'):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split('|')]


_BADGE_KEYS = frozenset({'status', 'priority', 'owner', 'stage', 'after', 'red'})


def _classify_status_pill(value: str) -> str:
    lower = value.strip().lower()
    if lower in ('ready-for-agent', 'ready'):
        return 'status-ready'
    if lower in ('closed', 'resolved'):
        return 'status-closed'
    if lower in ('needs-review', 'needs-close'):
        return 'status-review'
    if lower in ('needs-info', 'needs-triage', 'draft', 'ready-for-human'):
        return 'status-warn'
    if 'red' in lower:
        return 'status-red'
    return 'status-neutral'


def _classify_header_pill(key: str, value: str) -> str:
    k = key.strip().lower()
    v = value.strip()
    vl = v.lower()
    if k == 'status':
        return _classify_status_pill(v)
    if k == 'red':
        return 'pill-red'
    if k == 'priority':
        if '高' in v or 'high' in vl:
            return 'pill-red'
        if '中' in v or 'medium' in vl:
            return 'pill-amber'
        return 'pill-neutral'
    if k == 'owner':
        return 'pill-green' if vl == 'push' else 'pill-blue'
    if k == 'stage':
        return 'pill-purple'
    return 'pill-neutral'


def _classify_h2(heading_text: str) -> str:
    lower = heading_text.lower()
    if '前提查證' in heading_text:
        return 'sec-premise'
    if 'decision' in lower or '裁決' in heading_text:
        return 'sec-decision'
    if '驗收' in heading_text or '突變' in heading_text:
        return 'sec-verify'
    if '不要做' in heading_text or '不做' in heading_text:
        return 'sec-avoid'
    if 'review' in lower or '審' in heading_text:
        return 'sec-review'
    if 'resolution' in lower or 'close' in lower:
        return 'sec-close'
    return 'sec-default'


def _match_list_item(line: str) -> tuple[int, str, int | None, str] | None:
    um = _UL_RE.match(line)
    if um:
        return (len(um.group(1).expandtabs(4)), 'ul', None, um.group(2))
    om = _OL_RE.match(line)
    if om:
        return (len(om.group(1).expandtabs(4)), 'ol', int(om.group(2)), om.group(3))
    return None


def _render_list_block(lines: list[str], idx: int) -> tuple[str, int]:
    n = len(lines)
    first = _match_list_item(lines[idx])
    assert first is not None
    base_indent, list_tag, start_num, _ = first
    items_html: list[str] = []
    while idx < n:
        m = _match_list_item(lines[idx])
        if not m:
            break
        indent, tag, _num, text = m
        if indent < base_indent:
            break
        if indent == base_indent and tag != list_tag:
            break
        if indent > base_indent:
            break
        item_parts = [_render_inline_markdown(text)]
        idx += 1
        while idx < n:
            sub = _match_list_item(lines[idx])
            if sub is None:
                break
            sub_indent = sub[0]
            if sub_indent > base_indent:
                sub_html, idx = _render_list_block(lines, idx)
                item_parts.append(sub_html)
            else:
                break
        items_html.append('<li>' + ''.join(item_parts) + '</li>')
    if list_tag == 'ol':
        open_tag = f'<ol start="{start_num}">' if start_num != 1 else '<ol>'
        return open_tag + ''.join(items_html) + '</ol>', idx
    return '<ul>' + ''.join(items_html) + '</ul>', idx


def _render_markdown_parts(md_text: str) -> tuple[str, list[tuple[str, str, str]], dict[str, str]]:
    """Lightweight, stdlib-only Markdown renderer returning (body_html, toc_items, header_map)."""
    lines = md_text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    n = len(lines)
    idx = 0
    parts: list[str] = []
    toc_items: list[tuple[str, str, str]] = []
    header_map: dict[str, str] = {}

    header_rows: list[tuple[str, str]] = []
    while idx < n:
        line = lines[idx]
        if not line.strip() or line.startswith('#'):
            break
        m = _HEADER_RE.match(line)
        if not m:
            break
        key, val = m.group(1), m.group(2)
        header_rows.append((key, val))
        if val.strip():
            header_map[key.lower()] = val.strip()
        idx += 1
    if header_rows:
        badge_items: list[str] = []
        meta_items: list[str] = []
        for k, v in header_rows:
            v_clean = v.strip()
            if k.lower() in _BADGE_KEYS:
                if v_clean:
                    pill_cls = _classify_header_pill(k, v_clean)
                    if k.lower() == 'priority':
                        pill_cls += ' meta-pill-wrap'
                    badge_items.append(
                        f'<span class="meta-pill {pill_cls}">'
                        f'{escape(k, quote=True)}: {escape(v_clean, quote=True)}</span>'
                    )
            elif v_clean:
                meta_items.append(
                    f'<dt>{escape(k, quote=True)}</dt><dd>{escape(v_clean, quote=True)}</dd>'
                )
        if badge_items:
            parts.append(f'<div class="ticket-badges">{"".join(badge_items)}</div>')
        if meta_items:
            parts.append(f'<dl class="ticket-meta">{"".join(meta_items)}</dl>')

    sec_idx = 0
    while idx < n:
        line = lines[idx]
        if not line.strip():
            idx += 1
            continue

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            fence_len = len(fence_match.group(1))
            info = fence_match.group(2).strip()
            raw_lang = info.split()[0] if info else ''
            lang = _FENCE_LANG_ALLOW_RE.sub('', raw_lang)
            close_re = re.compile(rf'^\s*`{{{fence_len},}}\s*$')
            idx += 1
            code_lines: list[str] = []
            while idx < n and not close_re.match(lines[idx]):
                code_lines.append(lines[idx])
                idx += 1
            if idx < n:
                idx += 1
            code_body = escape('\n'.join(code_lines), quote=True)
            if lang:
                parts.append(
                    f'<div class="code-block">'
                    f'<span class="code-lang">{escape(lang, quote=True)}</span>'
                    f'<pre><code>{code_body}</code></pre></div>'
                )
            else:
                parts.append(f'<pre><code>{code_body}</code></pre>')
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            level = len(heading_match.group(1))
            raw_heading = heading_match.group(2).strip()
            if level == 2:
                sec_idx += 1
                sec_id = f'sec-{sec_idx}'
                sec_cls = _classify_h2(raw_heading)
                toc_items.append((sec_id, raw_heading, sec_cls))
                cls_attr = f' class="{sec_cls}"' if sec_cls else ''
                parts.append(f'<h2 id="{sec_id}"{cls_attr}>{_render_inline_markdown(raw_heading)}</h2>')
            else:
                parts.append(f'<h{level}>{_render_inline_markdown(raw_heading)}</h{level}>')
            idx += 1
            continue

        if _HR_RE.match(line):
            parts.append('<hr>')
            idx += 1
            continue

        if line.lstrip().startswith('>'):
            quote_lines: list[str] = []
            while idx < n and lines[idx].lstrip().startswith('>'):
                quote_lines.append(re.sub(r'^\s*>\s?', '', lines[idx]))
                idx += 1
            rendered_quote = '<br>'.join(_render_inline_markdown(q) for q in quote_lines)
            parts.append(f'<blockquote><p>{rendered_quote}</p></blockquote>')
            continue

        if _is_table_start(lines, idx):
            headers = _split_table_row(lines[idx])
            idx += 2
            body_rows: list[list[str]] = []
            while idx < n and lines[idx].strip() and '|' in lines[idx]:
                body_rows.append(_split_table_row(lines[idx]))
                idx += 1
            thead = ''.join(f'<th>{_render_inline_markdown(cell)}</th>' for cell in headers)
            tbody = ''.join(
                '<tr>' + ''.join(f'<td>{_render_inline_markdown(cell)}</td>' for cell in row) + '</tr>'
                for row in body_rows
            )
            parts.append(f'<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table>')
            continue

        if _match_list_item(line) is not None:
            list_html, idx = _render_list_block(lines, idx)
            parts.append(list_html)
            continue

        para_lines: list[str] = []
        while idx < n and lines[idx].strip():
            cur = lines[idx]
            if (
                _FENCE_RE.match(cur)
                or _HEADING_RE.match(cur)
                or _HR_RE.match(cur)
                or cur.lstrip().startswith('>')
                or _is_table_start(lines, idx)
                or _UL_RE.match(cur)
                or _OL_RE.match(cur)
            ):
                break
            para_lines.append(_render_inline_markdown(cur))
            idx += 1
        parts.append('<p>' + '\n'.join(para_lines) + '</p>')

    return '\n'.join(parts), toc_items, header_map


def _render_markdown_html(md_text: str) -> str:
    """Lightweight, stdlib-only Markdown to safe HTML renderer for ticket files."""
    body, _, _ = _render_markdown_parts(md_text)
    return body


_TICKET_PAGE_TEMPLATE = """<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · board</title>
<style>
:root {{
  --bg: #f5f7fb; --fg: #1e2430; --heading-fg: #0f172a; --muted: #647082;
  --card: #ffffff; --line: #d8dee8; --blue: #2563eb;
  --code-bg: #eef2ff; --code-border: #dbe4ff; --code-fg: #3730a3;
  --th-bg: #f1f5f9; --zebra: #f8fafc; --table-border: #e2e8f0;
  --quote-bar: #d97706; --quote-bg: #fffbeb; --quote-fg: #78350f;
  --pill-green-bg: #dcfce7; --pill-green-bd: #bbf7d0; --pill-green-fg: #15803d;
  --pill-closed-bg: #ecfdf5; --pill-closed-bd: #a7f3d0; --pill-closed-fg: #047857;
  --pill-blue-bg: #dbeafe; --pill-blue-bd: #bfdbfe; --pill-blue-fg: #1d4ed8;
  --pill-purple-bg: #f3e8ff; --pill-purple-bd: #e9d5ff; --pill-purple-fg: #7e22ce;
  --pill-amber-bg: #fef3c7; --pill-amber-bd: #fde68a; --pill-amber-fg: #b45309;
  --pill-red-bg: #fee2e2; --pill-red-bd: #fecaca; --pill-red-fg: #b91c1c;
  --pill-neutral-bg: #f5f7fb; --pill-neutral-bd: #d8dee8; --pill-neutral-fg: #647082;
  --sec-premise-bar: #64748b; --sec-premise-bg: #f8fafc; --sec-premise-fg: #334155;
  --sec-decision-bar: #2563eb; --sec-decision-bg: #f5f9ff; --sec-decision-fg: #1e3a8a;
  --sec-verify-bar: #16a34a; --sec-verify-bg: #f4fbf6; --sec-verify-fg: #14532d;
  --sec-avoid-bar: #d97706; --sec-avoid-bg: #fffbf2; --sec-avoid-fg: #78350f;
  --sec-review-bar: #9333ea; --sec-review-bg: #faf5ff; --sec-review-fg: #581c87;
  --sec-close-bar: #0d9488; --sec-close-bg: #f0fdfa; --sec-close-fg: #115e59;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0f131a; --fg: #e2e8f0; --heading-fg: #f8fafc; --muted: #94a3b8;
    --card: #161b24; --line: #2a3344; --blue: #60a5fa;
    --code-bg: #232a3b; --code-border: #334155; --code-fg: #c7d2fe;
    --th-bg: #212836; --zebra: #1a202c; --table-border: #2a3344;
    --quote-bar: #fbbf24; --quote-bg: #262015; --quote-fg: #fde68a;
    --pill-green-bg: #14261c; --pill-green-bd: #166534; --pill-green-fg: #4ade80;
    --pill-closed-bg: #152420; --pill-closed-bd: #2a4a3f; --pill-closed-fg: #86efac;
    --pill-blue-bg: #16233b; --pill-blue-bd: #1e40af; --pill-blue-fg: #93c5fd;
    --pill-purple-bg: #241736; --pill-purple-bd: #6b21a8; --pill-purple-fg: #d8b4fe;
    --pill-amber-bg: #2a2112; --pill-amber-bd: #92400e; --pill-amber-fg: #fcd34d;
    --pill-red-bg: #2d1619; --pill-red-bd: #991b1b; --pill-red-fg: #fca5a5;
    --pill-neutral-bg: #1e2430; --pill-neutral-bd: #334155; --pill-neutral-fg: #cbd5e1;
    --sec-premise-bar: #94a3b8; --sec-premise-bg: #1e2430; --sec-premise-fg: #cbd5e1;
    --sec-decision-bar: #60a5fa; --sec-decision-bg: #162033; --sec-decision-fg: #bfdbfe;
    --sec-verify-bar: #4ade80; --sec-verify-bg: #14261c; --sec-verify-fg: #bbf7d0;
    --sec-avoid-bar: #fbbf24; --sec-avoid-bg: #262015; --sec-avoid-fg: #fde68a;
    --sec-review-bar: #c084fc; --sec-review-bg: #231932; --sec-review-fg: #e9d5ff;
    --sec-close-bar: #2dd4bf; --sec-close-bg: #132626; --sec-close-fg: #99f6e4;
  }}
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{ margin: 0; background: var(--bg); color: var(--fg);
  font: 15px/1.65 system-ui, -apple-system, "Segoe UI", "Microsoft JhengHei", "PingFang TC", "Noto Sans TC", "Noto Sans CJK TC", sans-serif; }}
header.ticket-path {{ position: sticky; top: 0; z-index: 10; display: flex; align-items: center;
  justify-content: space-between; gap: 12px; padding: 10px 24px; border-bottom: 1px solid var(--line);
  background: var(--card); color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 13px; }}
.ticket-path-text {{ word-break: break-all; }}
main.ticket-layout {{ max-width: 1120px; margin: 0 auto; padding: 24px 24px 48px;
  display: grid; grid-template-columns: minmax(0, 1fr) 220px; gap: 20px; align-items: start; }}
main.ticket-layout.single-col {{ max-width: 880px; grid-template-columns: minmax(0, 1fr); }}
article.md {{ background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 24px 28px; min-width: 0; }}
.ticket-badges {{ display: flex; flex-wrap: wrap; gap: 8px; margin: 0 0 14px; }}
.meta-pill {{ display: inline-flex; align-items: center; padding: 2px 10px; border-radius: 999px;
  font-size: 12px; font-weight: 600; line-height: 1.5; white-space: nowrap;
  font-family: system-ui, -apple-system, "Segoe UI", "Microsoft JhengHei", "Noto Sans TC", sans-serif;
  background: var(--pill-neutral-bg); border: 1px solid var(--pill-neutral-bd); color: var(--pill-neutral-fg); }}
.meta-pill-wrap {{ white-space: normal; overflow-wrap: anywhere; max-width: 100%; }}
.status-ready, .pill-green {{ background: var(--pill-green-bg); border-color: var(--pill-green-bd); color: var(--pill-green-fg); }}
.status-closed {{ background: var(--pill-closed-bg); border-color: var(--pill-closed-bd); color: var(--pill-closed-fg); }}
.status-review, .pill-blue {{ background: var(--pill-blue-bg); border-color: var(--pill-blue-bd); color: var(--pill-blue-fg); }}
.pill-purple {{ background: var(--pill-purple-bg); border-color: var(--pill-purple-bd); color: var(--pill-purple-fg); }}
.status-warn, .pill-amber {{ background: var(--pill-amber-bg); border-color: var(--pill-amber-bd); color: var(--pill-amber-fg); }}
.status-red, .pill-red {{ background: var(--pill-red-bg); border-color: var(--pill-red-bd); color: var(--pill-red-fg); }}
.ticket-meta {{ display: grid; grid-template-columns: auto 1fr; gap: 4px 14px; margin: 0 0 18px; padding: 10px 14px;
  background: var(--bg); border: 1px solid var(--line); border-radius: 8px; font-size: 13px; }}
.ticket-meta dt {{ font-weight: 700; color: var(--muted); }}
.ticket-meta dd {{ margin: 0; overflow-wrap: anywhere; }}
h1, h2, h3, h4 {{ margin: 22px 0 10px; line-height: 1.35; color: var(--heading-fg); }}
h1 {{ font-size: 22px; font-weight: 800; margin-top: 0; padding-bottom: 10px; border-bottom: 1px solid var(--line); }}
h2 {{ font-size: 16.5px; font-weight: 700; padding: 6px 12px; border-radius: 6px;
  border-left: 4px solid var(--sec-decision-bar); background: var(--sec-decision-bg); color: var(--sec-decision-fg);
  scroll-margin-top: 64px; }}
h2.sec-premise {{ border-left-color: var(--sec-premise-bar); background: var(--sec-premise-bg); color: var(--sec-premise-fg); }}
h2.sec-decision {{ border-left-color: var(--sec-decision-bar); background: var(--sec-decision-bg); color: var(--sec-decision-fg); }}
h2.sec-verify {{ border-left-color: var(--sec-verify-bar); background: var(--sec-verify-bg); color: var(--sec-verify-fg); }}
h2.sec-avoid {{ border-left-color: var(--sec-avoid-bar); background: var(--sec-avoid-bg); color: var(--sec-avoid-fg); }}
h2.sec-review {{ border-left-color: var(--sec-review-bar); background: var(--sec-review-bg); color: var(--sec-review-fg); }}
h2.sec-close {{ border-left-color: var(--sec-close-bar); background: var(--sec-close-bg); color: var(--sec-close-fg); }}
h3 {{ font-size: 15.5px; }}
h4 {{ font-size: 14.5px; }}
p {{ margin: 10px 0; overflow-wrap: anywhere; }}
ul, ol {{ margin: 10px 0; padding-left: 24px; }}
li > ul, li > ol {{ margin: 4px 0; }}
li {{ margin: 4px 0; overflow-wrap: anywhere; }}
blockquote {{ margin: 12px 0; padding: 8px 14px; border-left: 4px solid var(--quote-bar);
  background: var(--quote-bg); color: var(--quote-fg); border-radius: 0 6px 6px 0; }}
blockquote p {{ margin: 0; }}
code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.88em;
  background: var(--code-bg); color: var(--code-fg); padding: 1px 5px; border-radius: 4px; border: 1px solid var(--code-border); }}
.code-block {{ position: relative; margin: 12px 0; }}
.code-block pre {{ margin: 0; }}
.code-lang {{ position: absolute; top: 8px; right: 10px; padding: 1px 7px; border-radius: 4px;
  background: #2a3344; color: #94a3b8; font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px; line-height: 1.4; pointer-events: none; }}
pre {{ margin: 12px 0; padding: 14px 16px; background: #181e29; color: #e2e8f0; border: 1px solid #2a3344;
  border-radius: 8px; overflow-x: auto; line-height: 1.5; }}
pre code {{ background: none; color: inherit; padding: 0; border: 0; font-size: 13px; }}
table {{ width: 100%; border-collapse: collapse; margin: 12px 0; font-size: 14px; }}
th, td {{ text-align: left; padding: 7px 10px; border: 1px solid var(--table-border); vertical-align: top; word-break: break-word; }}
th {{ background: var(--th-bg); color: var(--muted); font-weight: 700; }}
tbody tr:nth-child(even) {{ background: var(--zebra); }}
hr {{ border: 0; border-top: 1px solid var(--line); margin: 20px 0; }}
a {{ color: var(--blue); text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
aside.ticket-toc {{ position: sticky; top: 64px; background: var(--card); border: 1px solid var(--line);
  border-radius: 10px; padding: 14px; max-height: calc(100vh - 88px); overflow-y: auto; }}
.toc-title {{ font-size: 12px; font-weight: 700; color: var(--muted); margin: 0 0 10px; }}
.toc-list {{ display: flex; flex-direction: column; gap: 6px; }}
.toc-link {{ display: block; padding: 3px 6px 3px 10px; border-left: 3.5px solid var(--sec-decision-bar);
  border-radius: 0 4px 4px 0; font-size: 12.5px; line-height: 1.4; color: var(--muted);
  overflow-wrap: anywhere; }}
.toc-link:hover {{ color: var(--fg); background: var(--bg); text-decoration: none; }}
.toc-link.sec-premise {{ border-left-color: var(--sec-premise-bar); }}
.toc-link.sec-decision {{ border-left-color: var(--sec-decision-bar); }}
.toc-link.sec-verify {{ border-left-color: var(--sec-verify-bar); }}
.toc-link.sec-avoid {{ border-left-color: var(--sec-avoid-bar); }}
.toc-link.sec-review {{ border-left-color: var(--sec-review-bar); }}
.toc-link.sec-close {{ border-left-color: var(--sec-close-bar); }}
@media (max-width: 1079px) {{
  main.ticket-layout {{ grid-template-columns: minmax(0, 1fr); max-width: 900px; }}
  aside.ticket-toc {{ display: none; }}
}}
</style>
</head>
<body>
<header class="ticket-path"><span class="ticket-path-text">{rel_path}</span>{header_pill}</header>
<main class="{layout_cls}"><article class="md">{body}</article>{toc_html}</main>
</body>
</html>
"""


def render_ticket(md_text: str, *, rel_path: str = '') -> str:
    """Render a complete ticket page, optionally naming its repository path."""
    body, toc_items, header_map = _render_markdown_parts(md_text)
    status_val = header_map.get('status', '')
    if status_val:
        status_cls = _classify_status_pill(status_val)
        header_pill = f'<span class="meta-pill {status_cls}">{escape(status_val, quote=True)}</span>'
    else:
        header_pill = ''
    if toc_items:
        toc_links = ''.join(
            f'<a href="#{sec_id}" class="toc-link {sec_cls}">{escape(title, quote=True)}</a>'
            for sec_id, title, sec_cls in toc_items
        )
        toc_html = (
            '<aside class="ticket-toc" aria-label="目錄">'
            '<div class="toc-title">目錄</div>'
            f'<nav class="toc-list">{toc_links}</nav>'
            '</aside>'
        )
        layout_cls = 'ticket-layout'
    else:
        toc_html = ''
        layout_cls = 'ticket-layout single-col'
    return _TICKET_PAGE_TEMPLATE.format(
        title=escape(Path(rel_path).name, quote=True),
        rel_path=escape(rel_path, quote=True),
        header_pill=header_pill,
        layout_cls=layout_cls,
        body=body,
        toc_html=toc_html,
    )
