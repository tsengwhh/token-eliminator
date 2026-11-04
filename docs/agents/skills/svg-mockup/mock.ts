// svg-mockup 的元件 helper：零依賴，Node 22+ 直接 `node <設計稿>.ts > out.svg`（型別剝除）。
// 元件就是回傳 Markup 的函式；字串插值一律跳脫，Markup 與 Markup[] 原樣接上。

export type Markup = { readonly markup: string };

const ESC: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };

export const esc = (value: unknown): string => String(value).replace(/[&<>"]/g, (c) => ESC[c]);

function piece(value: unknown): string {
  if (value === null || value === undefined || value === false) return '';
  if (Array.isArray(value)) return value.map(piece).join('');
  if (typeof value === 'object' && 'markup' in (value as object)) return (value as Markup).markup;
  return esc(value);
}

/** svg`<rect width="${w}"/>${children}`：插值會跳脫，巢狀元件原樣接上。 */
export function svg(strings: TemplateStringsArray, ...values: unknown[]): Markup {
  let out = strings[0];
  values.forEach((value, i) => { out += piece(value) + strings[i + 1]; });
  return { markup: out };
}

/** 估字寬：CJK 與全形算 1em，其餘 0.58em。只用來折行與檢查溢出，不求精準。 */
export function textWidth(text: string, fontPx: number): number {
  let em = 0;
  for (const ch of text) em += /[⺀-鿿豈-﫿＀-￯]/.test(ch) ? 1 : 0.58;
  return em * fontPx;
}

/** 依寬度折行：拉丁字不從中間切開（CJK 可以逐字斷）。 */
export function wrap(text: string, maxPx: number, fontPx: number): string[] {
  const tokens = text.match(/[⺀-鿿豈-﫿＀-￯]|[^\s⺀-鿿豈-﫿＀-￯]+|\s+/g) ?? [];
  const lines: string[] = [];
  let line = '';
  for (const token of tokens) {
    const next = line + token;
    const closing = /^[)\]}）」』】、，。：；！？]/.test(token);  // 收尾標點黏在前一行，不自成一行
    if (line.trim() && !closing && textWidth(next.trimEnd(), fontPx) > maxPx) {
      lines.push(line.trimEnd());
      line = token.trimStart();
    } else {
      line = next;
    }
  }
  if (line.trim()) lines.push(line.trimEnd());
  // 比整行還寬的單字（路徑、hash、沒有空格的長字）照 CSS 的 break-word 逐字切開，不讓它穿出邊界。
  return lines.flatMap((one) => {
    if (textWidth(one, fontPx) <= maxPx) return [one];
    const parts: string[] = [];
    let part = '';
    for (const ch of one) {
      if (part && textWidth(part + ch, fontPx) > maxPx) { parts.push(part); part = ''; }
      part += ch;
    }
    return part ? [...parts, part] : parts;
  });
}

/** 多行 <text>：回傳元件與實際佔的高度，排版時用高度往下推。 */
export function Text(p: { x: number; y: number; text: string; maxPx: number; fontPx: number;
                          fill: string; weight?: number; lineGap?: number }): { el: Markup; height: number } {
  const lines = wrap(p.text, p.maxPx, p.fontPx);
  const step = p.fontPx + (p.lineGap ?? 4);
  const el = svg`<text x="${p.x}" y="${p.y}" font-size="${p.fontPx}" fill="${p.fill}" font-weight="${p.weight ?? 400}">${
    lines.map((line, i) => svg`<tspan x="${p.x}" dy="${i === 0 ? 0 : step}">${line}</tspan>`)}</text>`;
  return { el, height: lines.length * step };
}

export function document(width: number, height: number, background: string, body: unknown): string {
  return svg`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" font-family="'Noto Sans TC','Microsoft JhengHei',sans-serif"><rect width="100%" height="100%" fill="${background}"/>${body}</svg>`.markup + '\n';
}
