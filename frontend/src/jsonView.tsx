import { useMemo, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import type { Json } from "./api";

const TOKEN_RE = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false)\b|\b(null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

export function prettyRecordedJson(content: string): string {
  try {
    JSON.parse(content);
  } catch {
    return content;
  }
  let depth = 0;
  const newline = () => "\n" + "  ".repeat(Math.min(depth, 32));
  return content.replace(/"(?:\\.|[^"\\])*"|\{\s*\}|\[\s*\]|[{}\[\],:]|\s+/g, token => {
    if (token.startsWith('"')) return token;
    if (token === "{" || token === "[") { depth++; return token + newline(); }
    if (token === "}" || token === "]") { depth--; return newline() + token; }
    if (token.startsWith("{") || token.startsWith("[")) return token.trim().replace(/\s+/g, "");
    if (token === ",") return "," + newline();
    return token === ":" ? ": " : "";
  });
}

function highlightJson(source: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let index = 0;
  for (const match of source.matchAll(TOKEN_RE)) {
    const offset = match.index ?? 0;
    if (offset > cursor) nodes.push(source.slice(cursor, offset));
    const [full, str, colon, boolVal, nullVal, numVal] = match;
    if (str !== undefined && colon !== undefined) {
      nodes.push(<span key={index++} className="jt-key">{str}</span>);
      nodes.push(colon);
    } else if (str !== undefined) {
      nodes.push(<span key={index++} className="jt-str">{str}</span>);
    } else if (boolVal !== undefined) {
      nodes.push(<span key={index++} className="jt-bool">{boolVal}</span>);
    } else if (nullVal !== undefined) {
      nodes.push(<span key={index++} className="jt-null">{nullVal}</span>);
    } else if (numVal !== undefined) {
      nodes.push(<span key={index++} className="jt-num">{numVal}</span>);
    } else {
      nodes.push(full);
    }
    cursor = offset + full.length;
  }
  if (cursor < source.length) nodes.push(source.slice(cursor));
  return nodes;
}

export function CopyButton({ text, label = "复制" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const box = document.createElement("textarea");
      box.value = text;
      box.style.position = "fixed";
      box.style.opacity = "0";
      document.body.appendChild(box);
      box.select();
      document.execCommand("copy");
      document.body.removeChild(box);
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }
  return (
    <button type="button" className="copy-btn" onClick={copy} aria-label={copied ? "已复制" : label}>
      {copied ? <Check size={13} /> : <Copy size={13} />}
      <span>{copied ? "已复制" : label}</span>
    </button>
  );
}

export function JsonCode({
  value,
  label,
  error = false,
  formattedJson = false,
}: {
  value: Json;
  label?: string;
  error?: boolean;
  formattedJson?: boolean;
}) {
  const raw = useMemo(() => {
    if (typeof value === "string") return formattedJson ? prettyRecordedJson(value) : value;
    return JSON.stringify(value, null, 2);
  }, [value, formattedJson]);

  const isJson = useMemo(() => {
    if (typeof value !== "string") return true;
    if (formattedJson) return true;
    const trimmed = value.trim();
    if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return false;
    try { JSON.parse(trimmed); return true; } catch { return false; }
  }, [value, formattedJson]);

  const content = useMemo(() => (isJson && !error ? highlightJson(raw) : raw), [isJson, error, raw]);

  return (
    <div className={"code-block" + (error ? " code-block-error" : "")}>
      <div className="code-block-head">
        {label ? <h4>{label}</h4> : <span />}
        <CopyButton text={raw} />
      </div>
      <pre><code>{content}</code></pre>
    </div>
  );
}
