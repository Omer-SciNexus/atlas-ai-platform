/**
 * A parser for server-sent events read from `fetch`.
 *
 * The browser's EventSource cannot be used for `/v1/ask`: it only sends GET requests and
 * cannot set the Authorization header.
 */

export interface SseMessage {
  event: string;
  data: string;
}

/** A line can end with CRLF, LF or a lone CR. The parser turns them all into LF. */
const LINE_END = /\r\n?/g;
const BLANK_LINE = "\n\n";

function parseBlock(block: string): SseMessage | null {
  let event = "message";
  const data: string[] = [];
  for (const line of block.split("\n")) {
    if (line === "" || line.startsWith(":")) continue; // empty or a comment (keep-alive)
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }
  return data.length > 0 ? { event, data: data.join("\n") } : null;
}

/**
 * Yield each complete event. Network chunks do not line up with events (one event can
 * arrive in pieces, and a multi-byte character can be cut in two), so text is buffered
 * until a blank line ends the event. An event that is cut off at the end is dropped.
 *
 * A CR at the end of a chunk is held back: the next chunk may start with the LF of the
 * same CRLF, and the pair must count as one line end, not two.
 */
export async function* parseSse(stream: ReadableStream<Uint8Array>): AsyncGenerator<SseMessage> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let heldCr = false;
  let finished = false;
  try {
    while (!finished) {
      const { done, value } = await reader.read();
      finished = done;
      let text = done ? decoder.decode() : decoder.decode(value, { stream: true });
      if (heldCr) text = `\r${text}`;
      heldCr = !done && text.endsWith("\r");
      if (heldCr) text = text.slice(0, -1);
      buffer += text.replace(LINE_END, "\n");
      for (let end = buffer.indexOf(BLANK_LINE); end !== -1; end = buffer.indexOf(BLANK_LINE)) {
        const message = parseBlock(buffer.slice(0, end));
        buffer = buffer.slice(end + BLANK_LINE.length);
        if (message) yield message;
      }
    }
  } finally {
    // The consumer stopped early (or the read failed): tell the server we are done.
    if (!finished) await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
}
