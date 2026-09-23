import { useState, type MouseEvent } from "react";

export function tryParseJson(value: string): unknown | undefined {
  const trimmed = value.trim();
  if (!(trimmed.startsWith("{") || trimmed.startsWith("["))) return undefined;
  try {
    return JSON.parse(trimmed) as unknown;
  } catch {
    return undefined;
  }
}

export function ValueView({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") {
    return <pre className="json-empty">—</pre>;
  }
  if (typeof value === "string") {
    const parsed = tryParseJson(value);
    if (isJsonContainer(parsed)) {
      return <JsonView value={parsed} parsedFromString />;
    }
    return <pre>{value}</pre>;
  }
  if (typeof value === "object") {
    return <JsonView value={value} />;
  }
  return <pre>{String(value)}</pre>;
}

export function JsonView({
  value,
  parsedFromString = false,
}: {
  value: unknown;
  parsedFromString?: boolean;
}) {
  return (
    <div className="json-view">
      <div className="json-toolbar">
        {parsedFromString && <span className="json-parsed-tag">parsed json</span>}
        <CopyJsonButton value={value} />
      </div>
      <JsonNode value={value} depth={0} />
    </div>
  );
}

export function formatRawJson(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function CopyJsonButton({ value }: { value: unknown }) {
  const [copied, setCopied] = useState(false);

  async function copy(event: MouseEvent<HTMLButtonElement>) {
    event.preventDefault();
    event.stopPropagation();
    const text = formatRawJson(value);
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.left = "-9999px";
      document.body.append(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  }

  return (
    <button type="button" className="ghost json-copy" onClick={(event) => void copy(event)}>
      {copied ? "已复制" : "复制 JSON"}
    </button>
  );
}

function JsonNode({
  value,
  depth,
  name,
}: {
  value: unknown;
  depth: number;
  name?: string;
}) {
  if (typeof value === "string") {
    const parsed = tryParseJson(value);
    if (isJsonContainer(parsed)) {
      return (
        <details className="json-node json-parsed-string" open={depth < 3}>
          <summary>
            {name && <span className="json-key">{name}</span>}
            <span className="json-parsed-tag">parsed json</span>
            <span className="json-preview">{preview(parsed)}</span>
          </summary>
          <JsonNode value={parsed} depth={Math.min(depth + 1, 1)} />
        </details>
      );
    }
    return (
      <div className="json-leaf">
        {name && <span className="json-key">{name}</span>}
        <span className="json-string">{JSON.stringify(value)}</span>
      </div>
    );
  }
  if (value === null) {
    return (
      <div className="json-leaf">
        {name && <span className="json-key">{name}</span>}
        <span className="json-null">null</span>
      </div>
    );
  }
  if (typeof value === "boolean" || typeof value === "number") {
    return (
      <div className="json-leaf">
        {name && <span className="json-key">{name}</span>}
        <span className={typeof value === "boolean" ? "json-bool" : "json-number"}>{String(value)}</span>
      </div>
    );
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return (
        <div className="json-leaf">
          {name && <span className="json-key">{name}</span>}
          <span className="json-preview">[]</span>
        </div>
      );
    }
    return (
      <details className="json-node" open={depth < 3}>
        <summary>
          {name && <span className="json-key">{name}</span>}
          <span className="json-preview">[{value.length}]</span>
        </summary>
        <div className="json-children">
          {value.map((item, index) => (
            <JsonNode key={index} value={item} depth={depth + 1} name={String(index)} />
          ))}
        </div>
      </details>
    );
  }
  if (typeof value === "object") {
    const entries = Object.entries(value);
    if (entries.length === 0) {
      return (
        <div className="json-leaf">
          {name && <span className="json-key">{name}</span>}
          <span className="json-preview">{"{}"}</span>
        </div>
      );
    }
    return (
      <details className="json-node" open={depth < 3}>
        <summary>
          {name && <span className="json-key">{name}</span>}
          <span className="json-preview">{preview(value)}</span>
        </summary>
        <div className="json-children">
          {entries.map(([key, item]) => (
            <JsonNode key={key} value={item} depth={depth + 1} name={key} />
          ))}
        </div>
      </details>
    );
  }
  return (
    <div className="json-leaf">
      {name && <span className="json-key">{name}</span>}
      <span>{String(value)}</span>
    </div>
  );
}

function isJsonContainer(value: unknown): value is object {
  return typeof value === "object" && value !== null;
}

function preview(value: unknown): string {
  if (Array.isArray(value)) return `[${value.length}]`;
  if (value && typeof value === "object") {
    const keys = Object.keys(value);
    return `{${keys.slice(0, 4).join(", ")}${keys.length > 4 ? ", …" : ""}}`;
  }
  return "";
}
