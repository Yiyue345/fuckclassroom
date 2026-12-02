export type InlineToken =
  | { kind: 'text'; text: string }
  | { kind: 'code'; text: string }
  | { kind: 'strong'; text: string }
  | { kind: 'em'; text: string }
  | { kind: 'del'; text: string }

export type MarkdownBlock =
  | { kind: 'heading'; level: 1 | 2 | 3 | 4; tokens: InlineToken[] }
  | { kind: 'paragraph'; tokens: InlineToken[] }
  | { kind: 'list'; ordered: boolean; items: InlineToken[][] }
  | { kind: 'blockquote'; lines: InlineToken[][] }
  | { kind: 'code'; language: string; content: string }
  | { kind: 'hr' }

const INLINE_PATTERN = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|~~[^~\n]+~~|\*[^*\n]+\*)/g

export function parseInlineTokens(text: string): InlineToken[] {
  const tokens: InlineToken[] = []
  let lastIndex = 0
  INLINE_PATTERN.lastIndex = 0

  let match: RegExpExecArray | null
  while ((match = INLINE_PATTERN.exec(text)) !== null) {
    if (match.index > lastIndex) {
      tokens.push({ kind: 'text', text: text.slice(lastIndex, match.index) })
    }
    const raw = match[0]
    if (raw.startsWith('`') && raw.endsWith('`')) {
      tokens.push({ kind: 'code', text: raw.slice(1, -1) })
    } else if (
      (raw.startsWith('**') && raw.endsWith('**')) ||
      (raw.startsWith('__') && raw.endsWith('__'))
    ) {
      tokens.push({ kind: 'strong', text: raw.slice(2, -2) })
    } else if (raw.startsWith('~~') && raw.endsWith('~~')) {
      tokens.push({ kind: 'del', text: raw.slice(2, -2) })
    } else if (raw.startsWith('*') && raw.endsWith('*')) {
      tokens.push({ kind: 'em', text: raw.slice(1, -1) })
    } else {
      tokens.push({ kind: 'text', text: raw })
    }
    lastIndex = match.index + raw.length
  }

  if (lastIndex < text.length) {
    tokens.push({ kind: 'text', text: text.slice(lastIndex) })
  }
  return tokens.length > 0 ? tokens : [{ kind: 'text', text }]
}

export function parseMarkdownBlocks(source: string): MarkdownBlock[] {
  const normalized = source.replace(/\r\n?/g, '\n')
  const lines = normalized.split('\n')
  const blocks: MarkdownBlock[] = []

  let index = 0
  while (index < lines.length) {
    const line = lines[index] ?? ''
    const trimmed = line.trim()

    if (!trimmed) {
      index += 1
      continue
    }

    // Fenced code block
    const fenceMatch = /^```([A-Za-z0-9_+-]*)\s*$/.exec(trimmed)
    if (fenceMatch) {
      const language = fenceMatch[1] ?? ''
      const codeLines: string[] = []
      index += 1
      while (index < lines.length && !/^```\s*$/.test((lines[index] ?? '').trim())) {
        codeLines.push(lines[index] ?? '')
        index += 1
      }
      if (index < lines.length) index += 1
      blocks.push({ kind: 'code', language, content: codeLines.join('\n') })
      continue
    }

    // Horizontal rule
    if (/^(?:[-*_]\s*){3,}$/.test(trimmed)) {
      blocks.push({ kind: 'hr' })
      index += 1
      continue
    }

    // Headings (# to ####)
    const headingMatch = /^(#{1,6})\s+(.*)$/.exec(trimmed)
    if (headingMatch) {
      const level = Math.min(4, Math.max(1, headingMatch[1].length)) as 1 | 2 | 3 | 4
      blocks.push({ kind: 'heading', level, tokens: parseInlineTokens(headingMatch[2].trim()) })
      index += 1
      continue
    }

    // Blockquote
    if (trimmed.startsWith('>')) {
      const quoteLines: InlineToken[][] = []
      while (index < lines.length) {
        const current = (lines[index] ?? '').trim()
        if (!current.startsWith('>')) break
        quoteLines.push(parseInlineTokens(current.replace(/^>\s?/, '')))
        index += 1
      }
      blocks.push({ kind: 'blockquote', lines: quoteLines })
      continue
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: InlineToken[][] = []
      while (index < lines.length) {
        const current = (lines[index] ?? '').trim()
        const itemMatch = /^[-*+]\s+(.*)$/.exec(current)
        if (!itemMatch) break
        items.push(parseInlineTokens(itemMatch[1]))
        index += 1
      }
      blocks.push({ kind: 'list', ordered: false, items })
      continue
    }

    // Ordered list
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items: InlineToken[][] = []
      while (index < lines.length) {
        const current = (lines[index] ?? '').trim()
        const itemMatch = /^\d+[.)]\s+(.*)$/.exec(current)
        if (!itemMatch) break
        items.push(parseInlineTokens(itemMatch[1]))
        index += 1
      }
      blocks.push({ kind: 'list', ordered: true, items })
      continue
    }

    // Paragraph: collect contiguous normal lines
    const paragraphLines: string[] = [trimmed]
    index += 1
    while (index < lines.length) {
      const next = (lines[index] ?? '').trim()
      if (
        !next ||
        /^```/.test(next) ||
        /^#{1,6}\s+/.test(next) ||
        next.startsWith('>') ||
        /^[-*+]\s+/.test(next) ||
        /^\d+[.)]\s+/.test(next) ||
        /^(?:[-*_]\s*){3,}$/.test(next)
      ) {
        break
      }
      paragraphLines.push(next)
      index += 1
    }
    blocks.push({ kind: 'paragraph', tokens: parseInlineTokens(paragraphLines.join(' ')) })
  }

  return blocks
}
