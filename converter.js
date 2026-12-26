"use strict";

const APP_VERSION = "1.5.3";
const APP_BUILD = "217";
const PACKAGE_FORMAT = "1.22";
const LIBRARY_PARENT_ID = "A66E5B76E5BF41EFA1D20B9866E7BC80";
const POSITION_PREFIX = "+EDrS";
const LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ";
const MAX_DEPTH = 5;
const LIMIT = 0xffffffff;
const CP437 =
  "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■\u00a0";

class Problem extends Error {}
class Damaged extends Error {}

const encoder = new TextEncoder();
const byName = new Intl.Collator("en", { numeric: true, sensitivity: "base" });

const CRC_TABLE = new Uint32Array(256).map((_, n) => {
  for (let i = 0; i < 8; i++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1;
  return n;
});

function crc32(bytes, crc = 0) {
  crc = ~crc;
  for (let i = 0; i < bytes.length; i++) crc = CRC_TABLE[(crc ^ bytes[i]) & 255] ^ (crc >>> 8);
  return ~crc >>> 0;
}

async function bytesOf(blob, from = 0, to = blob.size) {
  return new Uint8Array(await blob.slice(from, to).arrayBuffer());
}

function viewOf(bytes) {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
}

function suffixOf(name) {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot).toLowerCase() : "";
}

function stemOf(name) {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

function splitPath(path) {
  return path
    .normalize("NFC")
    .replace(/\\/g, "/")
    .split("/")
    .map((part) => part.trim())
    .filter((part) => part && part !== "." && part !== "..");
}

function isJunk(parts) {
  return parts.some(
    (part) => /^(\.|~\$|__MACOSX)/.test(part) || ["Thumbs.db", "desktop.ini", "archive.json"].includes(part)
  );
}

function isArchive(name) {
  return [".zip", ".rar", ".7z"].includes(suffixOf(name));
}

let lastPost = 0;
function report(fraction, name) {
  const now = performance.now();
  if (now - lastPost > 60) {
    lastPost = now;
    postMessage({ kind: "progress", fraction, name });
  }
}

async function kindOf(blob) {
  const start = await bytesOf(blob, 0, 8);
  const starts = (...wanted) => wanted.every((value, i) => start[i] === value);
  if (starts(0x52, 0x61, 0x72, 0x21, 0x1a, 0x07)) return "rar";
  if (starts(0x37, 0x7a, 0xbc, 0xaf, 0x27, 0x1c)) return "7z";
  const entries = await listZip(blob).catch((error) => {
    if (error instanceof Damaged) return null;
    throw error;
  });
  if (!entries) return "unknown";
  const manifest = entries.find((entry) => entry.name === "archive.json");
  if (manifest) {
    try {
      const found = JSON.parse(new TextDecoder().decode((await readEntry(blob, manifest)).bytes));
      if (found && found.type === "dataExport" && "items" in found) return "noteful";
    } catch (error) {
      if (!(error instanceof SyntaxError || error instanceof Damaged)) throw error;
    }
  }
  return "zip";
}

function decodeName(bytes, utf8) {
  try {
    return new TextDecoder("utf-8", { fatal: !utf8 }).decode(bytes);
  } catch {
    return Array.from(bytes, (b) => (b < 128 ? String.fromCharCode(b) : CP437[b - 128])).join("");
  }
}

async function listZip(blob) {
  const tailStart = Math.max(0, blob.size - 65557);
  const tail = await bytesOf(blob, tailStart);
  const view = viewOf(tail);
  let at = tail.length - 22;
  while (at >= 0 && view.getUint32(at, true) !== 0x06054b50) at--;
  if (at < 0) throw new Damaged();

  let count = view.getUint16(at + 10, true);
  let size = view.getUint32(at + 12, true);
  let offset = view.getUint32(at + 16, true);
  let base = tailStart + at - size - offset;
  if (count === 0xffff || size === LIMIT || offset === LIMIT) {
    if (at >= 20 && view.getUint32(at - 20, true) === 0x07064b50) {
      const where = Number(view.getBigUint64(at - 12, true));
      const big = viewOf(await bytesOf(blob, where, where + 56));
      if (big.byteLength < 56 || big.getUint32(0, true) !== 0x06064b50) throw new Damaged();
      count = Number(big.getBigUint64(32, true));
      size = Number(big.getBigUint64(40, true));
      offset = Number(big.getBigUint64(48, true));
      base = 0;
    }
  }
  if (base < 0) throw new Damaged();

  const bytes = await bytesOf(blob, base + offset, base + offset + size);
  const list = viewOf(bytes);
  const entries = [];
  for (let i = 0, p = 0; i < count; i++) {
    if (p + 46 > bytes.length || list.getUint32(p, true) !== 0x02014b50) throw new Damaged();
    const flags = list.getUint16(p + 8, true);
    const nameLength = list.getUint16(p + 28, true);
    const extraLength = list.getUint16(p + 30, true);
    const nameEnd = p + 46 + nameLength;
    const entry = {
      name: decodeName(bytes.subarray(p + 46, nameEnd), (flags & 0x800) !== 0),
      locked: (flags & 1) !== 0,
      method: list.getUint16(p + 10, true),
      crc: list.getUint32(p + 16, true),
      packed: list.getUint32(p + 20, true),
      size: list.getUint32(p + 24, true),
      at: list.getUint32(p + 42, true),
    };
    for (let q = nameEnd; q + 4 <= nameEnd + extraLength; q += 4 + list.getUint16(q + 2, true)) {
      if (list.getUint16(q, true) !== 1) continue;
      let r = q + 4;
      for (const key of ["size", "packed", "at"]) {
        if (entry[key] === LIMIT) {
          entry[key] = Number(list.getBigUint64(r, true));
          r += 8;
        }
      }
    }
    entry.at += base;
    entries.push(entry);
    p = nameEnd + extraLength + list.getUint16(p + 32, true);
  }
  return entries;
}

async function readEntry(blob, entry) {
  const head = viewOf(await bytesOf(blob, entry.at, entry.at + 30));
  if (head.byteLength < 30 || head.getUint32(0, true) !== 0x04034b50) throw new Damaged();
  const start = entry.at + 30 + head.getUint16(26, true) + head.getUint16(28, true);
  const packed = blob.slice(start, start + entry.packed);
  let bytes;
  if (entry.method === 0) {
    bytes = await bytesOf(packed);
  } else if (entry.method === 8) {
    let inflate;
    try {
      inflate = new DecompressionStream("deflate-raw");
    } catch {
      throw new Problem("This browser is too old to open zips. Update it, or use the desktop version.");
    }
    try {
      bytes = new Uint8Array(await new Response(packed.stream().pipeThrough(inflate)).arrayBuffer());
    } catch {
      throw new Damaged();
    }
  } else {
    throw new Problem("This zip uses a type of compression browsers can’t read. Extract it, zip it again normally, and try that.");
  }
  if (bytes.length !== entry.size || crc32(bytes) !== entry.crc) throw new Damaged();
  return { bytes, crc: entry.crc };
}

function takePdf(found, parts, bytes, crc) {
  const start = String.fromCharCode(...bytes.subarray(0, 1024));
  if (start.includes("%PDF")) {
    found.pdfs.push({ parts, blob: new Blob([bytes]), size: bytes.length, crc: crc ?? crc32(bytes) });
  } else {
    found.skipped.push({ parts, why: bytes.length ? "not a real PDF" : "empty" });
  }
}

async function readZip(blob, label, depth) {
  const found = { pdfs: [], skipped: [] };
  const entries = await listZip(blob);
  const total = entries.reduce((sum, entry) => sum + entry.packed, 0) || 1;
  let done = 0;
  for (const entry of entries) {
    const parts = splitPath(entry.name);
    if (depth === 0) report(done / total, parts[parts.length - 1]);
    done += entry.packed;
    if (!parts.length || /[\\/]$/.test(entry.name) || isJunk(parts)) continue;
    const name = parts[parts.length - 1];
    if (suffixOf(name) !== ".pdf" && !isArchive(name)) {
      found.skipped.push({ parts, why: "not a PDF" });
      continue;
    }
    if (entry.locked) throw new Problem(`“${label}” has a password. Extract it first, then zip it without one.`);
    let file;
    try {
      file = await readEntry(blob, entry);
    } catch (error) {
      if (!(error instanceof Damaged)) throw error;
      found.skipped.push({ parts, why: "damaged" });
      continue;
    }
    if (isArchive(name)) await addInner(found, new Blob([file.bytes]), parts, depth + 1);
    else takePdf(found, parts, file.bytes, file.crc);
  }
  return found;
}

async function readRar(blob, label, depth) {
  if (!self.UnrarKit) importScripts("unrar.js");
  const found = { pdfs: [], skipped: [] };
  const inner = [];
  const locked = new Problem(`“${label}” has a password. Extract it first, then zip it without one.`);
  try {
    const extractor = await UnrarKit.open(await blob.arrayBuffer());
    const headers = [...extractor.getFileList().fileHeaders];
    if (headers.some((header) => header.flags.encrypted)) throw locked;
    const wanted = new Set();
    for (const header of headers) {
      const parts = splitPath(header.name);
      if (!parts.length || header.flags.directory || isJunk(parts)) continue;
      const name = parts[parts.length - 1];
      if (suffixOf(name) === ".pdf" || isArchive(name)) wanted.add(header.name);
      else found.skipped.push({ parts, why: "not a PDF" });
    }
    let done = 0;
    for (const file of extractor.extract({ files: (header) => wanted.has(header.name) }).files) {
      if (!file.extraction) continue;
      const parts = splitPath(file.fileHeader.name);
      const name = parts[parts.length - 1];
      if (depth === 0) report(++done / wanted.size, name);
      if (isArchive(name)) inner.push({ parts, blob: new Blob([file.extraction]) });
      else takePdf(found, parts, file.extraction);
    }
  } catch (error) {
    if (error instanceof Problem) throw error;
    if (/password/i.test(`${error.reason} ${error.message}`)) throw locked;
    throw new Problem(`I couldn’t unpack all of “${label}”, so I stopped. It may be damaged, or one part of a bigger set.`);
  }
  for (const item of inner) await addInner(found, item.blob, item.parts, depth + 1);
  return found;
}

async function readArchive(blob, label, depth = 0, kind = null) {
  kind = kind || (await kindOf(blob));
  if (kind === "rar") return readRar(blob, label, depth);
  if (kind === "7z") throw new Problem("The web version can’t open .7z files. Extract it and zip it, or use the desktop version.");
  if (kind === "unknown") throw new Problem(`I can’t open “${label}”. It isn’t a zip or rar, or it’s damaged.`);
  return readZip(blob, label, depth);
}

async function addInner(found, blob, parts, depth) {
  if (depth > MAX_DEPTH) {
    found.skipped.push({ parts, why: "too many zips inside zips" });
    return;
  }
  const name = stemOf(parts[parts.length - 1]);
  let more;
  try {
    more = await readArchive(blob, name, depth);
  } catch (error) {
    if (!(error instanceof Problem || error instanceof Damaged)) throw error;
    found.skipped.push({ parts, why: "couldn’t open it" });
    return;
  }
  const doubled = more.pdfs.every((pdf) => pdf.parts.length > 1 && pdf.parts[0] === name);
  const above = doubled ? parts.slice(0, -1) : [...parts.slice(0, -1), name];
  for (const pdf of more.pdfs) found.pdfs.push({ ...pdf, parts: [...above, ...pdf.parts] });
  for (const item of more.skipped) found.skipped.push({ ...item, parts: [...above, ...item.parts] });
}

async function readList(list) {
  const found = { pdfs: [], skipped: [] };
  let done = 0;
  for (const { path, file } of list) {
    const parts = splitPath(path);
    report(done++ / list.length, parts[parts.length - 1]);
    if (!parts.length || isJunk(parts)) continue;
    const name = parts[parts.length - 1];
    if (suffixOf(name) === ".pdf") takePdf(found, parts, await bytesOf(file));
    else if (isArchive(name)) await addInner(found, file, parts, 1);
    else found.skipped.push({ parts, why: "not a PDF" });
  }
  return found;
}

function wrap(found, label) {
  const tops = new Set(found.pdfs.map((pdf) => pdf.parts[0]));
  if (tops.size === 1 && found.pdfs.every((pdf) => pdf.parts.length > 1)) return found;
  label = label.normalize("NFC");
  for (const pdf of found.pdfs) pdf.parts = [label, ...pdf.parts];
  for (const item of found.skipped) item.parts = [label, ...item.parts];
  return found;
}

function makeTree(pdfs) {
  const node = () => ({ folders: new Map(), files: new Map(), taken: new Set() });
  const tree = node();
  for (const pdf of pdfs) {
    let here = tree;
    for (const name of pdf.parts.slice(0, -1)) {
      if (!here.folders.has(name)) here.folders.set(name, node());
      here = here.folders.get(name);
    }
    const last = pdf.parts[pdf.parts.length - 1];
    const stem = stemOf(last);
    const suffix = last.slice(stem.length);
    let name = last;
    for (let n = 2; here.taken.has(name.toLowerCase()); n++) name = `${stem} (${n})${suffix}`;
    here.taken.add(name.toLowerCase());
    here.files.set(name, pdf);
  }
  return tree;
}

function sorted(map) {
  return [...map].sort(([a], [b]) => byName.compare(a, b) || (a < b ? -1 : 1));
}

function newId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("").toUpperCase();
}

function walk(tree, noteful) {
  const items = [];
  const entries = [];
  let counter = 0;
  const visit = (node, parentId, above) => {
    for (const [name, pdf] of sorted(node.files)) {
      items.push({
        subtype: 0,
        id: newId(),
        parentId,
        name: stemOf(name),
        isDrawing: true,
        relativePath: `/${above}${name}`,
      });
      entries.push({ name: above + name, pdf });
    }
    for (const [name, child] of sorted(node.folders)) {
      const id = newId();
      const high = Math.floor(counter / LETTERS.length) % LETTERS.length;
      const low = counter++ % LETTERS.length;
      items.push({
        parentId,
        position: POSITION_PREFIX + LETTERS[high] + LETTERS[low],
        colorIndex: 5,
        id,
        isFolder: true,
        subtype: 0,
        relativePath: `/${above}${name}`,
        name,
        icon: "",
      });
      entries.push({ name: `${above}${name}/`, pdf: null });
      visit(child, id, `${above}${name}/`);
    }
  };
  visit(tree, LIBRARY_PARENT_ID, "");
  if (noteful) {
    const manifest = {
      appVersion: APP_VERSION,
      appBuild: APP_BUILD,
      packageFormatVersion: PACKAGE_FORMAT,
      version: 1,
      type: "dataExport",
      createdAt: new Date().toISOString().replace(/\.\d+Z$/, "Z"),
      items,
    };
    const text = JSON.stringify(manifest, null, 2)
      .replace(/^(\s*"(?:[^"\\]|\\.)*"): /gm, "$1 : ")
      .replace(/\//g, "\\/");
    const bytes = encoder.encode(text);
    entries.unshift({ name: "archive.json", pdf: { blob: new Blob([bytes]), size: bytes.length, crc: crc32(bytes) } });
  }
  return entries;
}

function buildZip(entries, utc) {
  const now = new Date();
  const get = (part) => now[`get${utc ? "UTC" : ""}${part}`]();
  const time = (get("Hours") << 11) | (get("Minutes") << 5) | (get("Seconds") >> 1);
  const date = ((get("FullYear") - 1980) << 9) | ((get("Month") + 1) << 5) | get("Date");
  const parts = [];
  const directory = [];
  let offset = 0;
  let directorySize = 0;
  for (const { name, pdf } of entries) {
    const label = encoder.encode(name);
    const size = pdf ? pdf.size : 0;
    const common = (view, at) => {
      view.setUint16(at, 20, true);
      view.setUint16(at + 2, 0x800, true);
      view.setUint16(at + 6, time, true);
      view.setUint16(at + 8, date, true);
      view.setUint32(at + 10, pdf ? pdf.crc : 0, true);
      view.setUint32(at + 14, size, true);
      view.setUint32(at + 18, size, true);
      view.setUint16(at + 22, label.length, true);
    };
    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    common(local, 4);
    parts.push(local.buffer, label);
    if (pdf) parts.push(pdf.blob);

    const central = new DataView(new ArrayBuffer(46));
    central.setUint32(0, 0x02014b50, true);
    central.setUint16(4, 0x0315, true);
    common(central, 6);
    central.setUint32(38, (pdf ? 0o100644 : 0o040755) * 0x10000, true);
    central.setUint32(42, offset, true);
    directory.push(central.buffer, label);
    directorySize += 46 + label.length;
    offset += 30 + label.length + size;
  }
  if (offset + directorySize > LIMIT || entries.length > 0xffff) {
    throw new Problem("That’s too big for the browser. Split it up, or use the desktop version.");
  }
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, entries.length, true);
  end.setUint16(10, entries.length, true);
  end.setUint32(12, directorySize, true);
  end.setUint32(16, offset, true);
  return new Blob([...parts, ...directory, end.buffer], { type: "application/zip" });
}

function outline(node) {
  const folders = sorted(node.folders).map(([name, child]) => outline({ ...child, name }));
  const files = sorted(node.files).map(([name]) => name);
  return { name: node.name, folders, files, count: files.length + folders.reduce((sum, folder) => sum + folder.count, 0) };
}

async function convert({ list, label }) {
  const single = list.length === 1 && !list[0].path.includes("/") && suffixOf(list[0].path) !== ".pdf";
  let kind = "folder";
  let found;
  if (single) {
    const { file, path } = list[0];
    label = stemOf(path);
    kind = await kindOf(file);
    postMessage({ kind: "found", type: kind, label });
    found = await readArchive(file, label, 0, kind);
  } else {
    postMessage({ kind: "found", type: kind, label });
    found = await readList(list);
  }
  const noteful = kind !== "noteful";
  if (!found.pdfs.length) {
    throw new Problem(
      noteful
        ? `There are no PDFs I can use in “${label}”.`
        : "There are no PDFs in this Noteful zip. Share it from Noteful again and choose PDF as the format."
    );
  }
  if (noteful) wrap(found, label);
  const tree = makeTree(found.pdfs);
  let name = `${label} Noteful.zip`;
  if (!noteful) {
    const only = tree.folders.size === 1 && !tree.files.size ? [...tree.folders.keys()][0] : label;
    name = `${only} from Noteful.zip`;
  }
  postMessage({
    kind: "done",
    blob: buildZip(walk(tree, noteful), noteful),
    name,
    noteful,
    outline: outline(tree),
    total: found.pdfs.length,
    skipped: found.skipped.map(({ parts, why }) => ({ name: parts.slice(-2).join(" / "), why })),
  });
}

onmessage = async ({ data }) => {
  try {
    await convert(data);
  } catch (error) {
    const words =
      error instanceof Problem
        ? error.message
        : error instanceof Damaged
          ? "This zip is damaged, so I can’t read it. Get a fresh copy and try again."
          : error instanceof RangeError || (error && error.name === "NotReadableError")
            ? "The browser couldn’t load all of it. It may be too big for this device. Try one class at a time."
            : `Something unexpected went wrong: ${(error && error.message) || error}`;
    postMessage({ kind: "problem", words });
  }
};
