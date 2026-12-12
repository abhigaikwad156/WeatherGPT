import { Fragment, type ReactNode } from "react";

type ListItem = { value: string; key: number };

function inlineMarkdown(value: string): ReactNode[] {
  const tokens = /(\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\*\*([^*]+)\*\*|`([^`]+)`)/g;
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = tokens.exec(value)) !== null) {
    if (match.index > cursor) nodes.push(value.slice(cursor, match.index));
    if (match[2] && match[3]) {
      nodes.push(<a href={match[3]} key={key} target="_blank" rel="noreferrer">{match[2]}</a>);
    } else if (match[4]) {
      nodes.push(<strong key={key}>{match[4]}</strong>);
    } else if (match[5]) {
      nodes.push(<code key={key}>{match[5]}</code>);
    }
    cursor = match.index + match[0].length;
    key += 1;
  }
  if (cursor < value.length) nodes.push(value.slice(cursor));
  return nodes;
}

function listItems(lines: string[], start: number, expression: RegExp): [ListItem[], number] {
  const items: ListItem[] = [];
  let index = start;
  while (index < lines.length) {
    const match = lines[index].match(expression);
    if (!match) break;
    items.push({ value: match[1], key: index });
    index += 1;
  }
  return [items, index];
}

/** Render assistant Markdown once, without interpreting user-authored content or raw HTML. */
export function MarkdownMessage({ content }: { content: string }) {
  const lines = content.replaceAll("\r\n", "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;

  while (index < lines.length) {
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }
    const codeFence = line.match(/^```([^`]*)$/);
    if (codeFence) {
      const code: string[] = [];
      index += 1;
      while (index < lines.length && lines[index] !== "```") code.push(lines[index++]);
      if (index < lines.length) index += 1;
      blocks.push(<pre key={blocks.length}><code className={codeFence[1] ? `language-${codeFence[1]}` : undefined}>{code.join("\n")}</code></pre>);
      continue;
    }
    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    if (heading) {
      const Heading = `h${heading[1].length}` as "h1" | "h2" | "h3";
      blocks.push(<Heading key={blocks.length}>{inlineMarkdown(heading[2])}</Heading>);
      index += 1;
      continue;
    }
    if (/^[-*]\s+/.test(line)) {
      const [items, next] = listItems(lines, index, /^[-*]\s+(.+)$/);
      blocks.push(<ul key={blocks.length}>{items.map((item) => <li key={item.key}>{inlineMarkdown(item.value)}</li>)}</ul>);
      index = next;
      continue;
    }
    if (/^\d+\.\s+/.test(line)) {
      const [items, next] = listItems(lines, index, /^\d+\.\s+(.+)$/);
      blocks.push(<ol key={blocks.length}>{items.map((item) => <li key={item.key}>{inlineMarkdown(item.value)}</li>)}</ol>);
      index = next;
      continue;
    }
    const paragraph: string[] = [line];
    index += 1;
    while (
      index < lines.length
      && lines[index].trim()
      && !/^```/.test(lines[index])
      && !/^#{1,3}\s+/.test(lines[index])
      && !/^[-*]\s+/.test(lines[index])
      && !/^\d+\.\s+/.test(lines[index])
    ) paragraph.push(lines[index++]);
    blocks.push(<p key={blocks.length}>{inlineMarkdown(paragraph.join("\n"))}</p>);
  }

  return <div className="message-markdown">{blocks.map((block, index) => <Fragment key={index}>{block}</Fragment>)}</div>;
}
