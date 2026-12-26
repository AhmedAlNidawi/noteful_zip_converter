import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import uuid
import zipfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

APP_VERSION = "1.5.3"
APP_BUILD = "217"
PACKAGE_FORMAT = "1.22"

LIBRARY_PARENT_ID = "A66E5B76E5BF41EFA1D20B9866E7BC80"

POSITION_PREFIX = "+EDrS"
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

MAX_DEPTH = 5
CHUNK = 1024 * 1024
ARCHIVES = (".zip", ".rar", ".7z")
DAMAGED = (zlib.error, zipfile.BadZipFile, EOFError)


LOCKED = re.compile(rb"(wrong|incorrect|enter) password|password is|encrypted = \+|encrypted (file|archive)"
                    rb"|encryption|passphrase")


class Problem(Exception):
    pass


class Cancelled(Exception):
    pass


class Pdf:
    def __init__(self, parts, size, opener):
        self.parts = parts
        self.size = size
        self.open = opener


class Result:
    def __init__(self, out, noteful, tree, total, skipped):
        self.out = out
        self.noteful = noteful
        self.tree = tree
        self.total = total
        self.skipped = skipped


def is_junk(parts):
    return any(p.startswith((".", "~$", "__MACOSX")) or p in ("Thumbs.db", "desktop.ini", "archive.json")
               for p in parts)


def pdf_trouble(opener):
    try:
        with opener() as f:
            return None if b"%PDF" in f.read(1024) else "not a real PDF"
    except DAMAGED:
        return "damaged"


def zip_parts(info):
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    name = unicodedata.normalize("NFC", name).replace("\\", "/")
    return tuple(p.strip() for p in name.split("/") if p.strip() not in ("", ".", ".."))


def wrap(pdfs, skipped, label):
    label = unicodedata.normalize("NFC", label)
    tops = {p.parts[0] for p in pdfs}
    if len(tops) == 1 and all(len(p.parts) > 1 for p in pdfs):
        return pdfs, skipped
    for p in pdfs:
        p.parts = (label,) + p.parts
    return pdfs, [((label,) + parts, why) for parts, why in skipped]


def kind_of(path):
    if path.is_dir():
        return "folder"
    with open(path, "rb") as f:
        start = f.read(8)
    if start.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if start.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    try:
        with zipfile.ZipFile(path) as z:
            if "archive.json" in z.namelist():
                found = json.loads(z.read("archive.json"))
                if isinstance(found, dict) and found.get("type") == "dataExport" and "items" in found:
                    return "noteful"
    except zipfile.BadZipFile:
        return "unknown"
    except (ValueError, RuntimeError, NotImplementedError, zlib.error):
        pass
    return "zip"


def unpackers(kind):
    if os.name == "nt":
        places = [os.environ.get(v) for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
        places = [Path(p) for p in places if p]
        unrar = [p / "WinRAR" / "UnRAR.exe" for p in places] + [shutil.which("UnRAR.exe")]
        seven = [p / "7-Zip" / "7z.exe" for p in places] + [shutil.which("7z.exe"), shutil.which("NanaZipC.exe")]
        tar = [Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"]
    else:
        unrar = [shutil.which("unrar")]
        seven = [shutil.which("7z"), shutil.which("7zz")]
        tar = [shutil.which("bsdtar"), "/usr/bin/tar" if sys.platform == "darwin" else None]
    found = []
    for name, options in (("unrar", unrar if kind == "rar" else []), ("7z", seven), ("tar", tar)):
        path = next((str(o) for o in options if o and Path(o).is_file()), None)
        if path:
            found.append((name, path))
    return found


def unpack(path, label, kind, keep_open, tick):
    hidden = {"creationflags": 0x08000000} if os.name == "nt" else {}
    for name, program in unpackers(kind):
        work = tempfile.TemporaryDirectory(prefix="noteful_", ignore_cleanup_errors=True) \
            if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory(prefix="noteful_")
        keep_open.append(Closer(work.cleanup))
        target = Path(work.name) / "out"
        target.mkdir()
        if name == "unrar":
            command = [program, "x", "-y", "-o+", "-p-", "-idq", str(path), str(target) + os.sep]
        elif name == "7z":
            command = [program, "x", "-y", "-bd", "-pnone", "-spd", f"-o{target}", str(path)]
        else:
            shutil.copyfile(path, Path(work.name) / "in.bin")
            command = [program, "-xf", "in.bin", "-C", "out"]
        with tempfile.TemporaryFile() as log:
            process = subprocess.Popen(command, cwd=work.name, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, **hidden)
            try:
                while process.poll() is None:
                    tick()
                    time.sleep(0.05)
            except BaseException:
                process.kill()
                process.wait()
                raise
            log.seek(0)
            said = log.read().lower()
        if process.returncode == 0:
            return target
        if LOCKED.search(said):
            raise Problem(f"\u201c{label}\u201d has a password. Extract it first and choose the folder.")
    if unpackers(kind):
        raise Problem(f"I couldn't unpack all of \u201c{label}\u201d, so I stopped. It may be damaged, "
                      "have a password, or be one part of a bigger set. Try extracting it yourself and choose the folder.")
    raise Problem(f"This computer has nothing that opens .{kind} files. Install 7-Zip (it's free), "
                  "or extract it somewhere else and choose the folder.")


class Closer:
    def __init__(self, job):
        self.close = job


def read_archive(path, label, keep_open, tick, depth=0):
    kind = kind_of(path)
    if kind in ("rar", "7z"):
        folder = unpack(path, label, kind, keep_open, tick)
        return read_folder(folder, keep_open, tick, depth)
    if kind == "unknown":
        raise Problem(f"I can't open \u201c{label}\u201d. It isn't a zip or rar, or it's damaged.")
    return read_zip(path, label, keep_open, tick, depth)


def add_inner(path, parts, pdfs, skipped, keep_open, tick, depth):
    if depth > MAX_DEPTH:
        skipped.append((parts, "too many zips inside zips"))
        return
    name = Path(parts[-1]).stem
    try:
        more, more_skipped = read_archive(path, name, keep_open, tick, depth)
    except Problem:
        skipped.append((parts, "couldn't open it"))
        return
    doubled = all(len(p.parts) > 1 and p.parts[0] == name for p in more)
    above = parts[:-1] if doubled else parts[:-1] + (name,)
    for p in more:
        p.parts = above + p.parts
    pdfs += more
    skipped += [(above + s, why) for s, why in more_skipped]


def read_zip(path, label, keep_open, tick, depth=0):
    z = zipfile.ZipFile(path)
    keep_open.append(z)
    pdfs, skipped = [], []
    for info in z.infolist():
        tick()
        parts = zip_parts(info)
        if not parts or info.is_dir() or info.filename.endswith("\\") or is_junk(parts):
            continue
        suffix = Path(parts[-1]).suffix.lower()
        if suffix != ".pdf" and suffix not in ARCHIVES:
            skipped.append((parts, "not a PDF"))
            continue
        if info.flag_bits & 0x1:
            raise Problem(f"\u201c{label}\u201d has a password. Extract it first and choose the folder.")
        if suffix == ".pdf":
            def opener(z=z, info=info):
                return z.open(info)
            why = pdf_trouble(opener)
            if why:
                skipped.append((parts, why))
            else:
                pdfs.append(Pdf(parts, info.file_size, opener))
            continue
        handle, inner = tempfile.mkstemp(prefix="noteful_")
        inner = Path(inner)
        keep_open.append(Closer(lambda inner=inner: inner.unlink()))
        try:
            with os.fdopen(handle, "wb") as dst, z.open(info) as src:
                shutil.copyfileobj(src, dst, CHUNK)
        except DAMAGED:
            skipped.append((parts, "damaged"))
            continue
        add_inner(inner, parts, pdfs, skipped, keep_open, tick, depth + 1)
    return pdfs, skipped


def read_folder(root, keep_open, tick, depth=0):
    pdfs, skipped = [], []
    for path in sorted(root.rglob("*")):
        tick()
        parts = tuple(unicodedata.normalize("NFC", p) for p in path.relative_to(root).parts)
        if path.is_symlink() or not path.is_file() or is_junk(parts):
            continue
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            def opener(path=path):
                return open(path, "rb")
            why = pdf_trouble(opener)
            if why:
                skipped.append((parts, why))
            else:
                pdfs.append(Pdf(parts, path.stat().st_size, opener))
        elif suffix in ARCHIVES:
            add_inner(path, parts, pdfs, skipped, keep_open, tick, depth + 1)
        else:
            skipped.append((parts, "not a PDF"))
    return pdfs, skipped


def new_id():
    return uuid.uuid4().hex.upper()


def natural_key(name):
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.casefold())
            for p in re.split(r"([0-9]+)", name) if p]


def make_tree(pdfs):
    tree = {"folders": {}, "files": {}}
    for pdf in pdfs:
        node = tree
        for name in pdf.parts[:-1]:
            node = node["folders"].setdefault(name, {"folders": {}, "files": {}})
        stem, suffix = os.path.splitext(pdf.parts[-1])
        taken = {n.casefold() for n in node["files"]}
        name, n = stem + suffix, 2
        while name.casefold() in taken:
            name, n = f"{stem} ({n}){suffix}", n + 1
        node["files"][name] = pdf
    return tree


def make_items(tree):
    items, entries = [], []
    counter = 0

    def add_folder(name, node, parent_id, parent_path):
        nonlocal counter
        folder_id = new_id()
        rel = f"{parent_path}/{name}"
        high, low = divmod(counter, len(LETTERS))
        counter += 1
        items.append({
            "parentId": parent_id,
            "position": POSITION_PREFIX + LETTERS[high % len(LETTERS)] + LETTERS[low],
            "colorIndex": 5,
            "id": folder_id,
            "isFolder": True,
            "subtype": 0,
            "relativePath": rel,
            "name": name,
            "icon": "",
        })
        entries.append((rel[1:] + "/", None))
        for file_name in sorted(node["files"], key=natural_key):
            file_rel = f"{rel}/{file_name}"
            items.append({
                "subtype": 0,
                "id": new_id(),
                "parentId": folder_id,
                "name": os.path.splitext(file_name)[0],
                "isDrawing": True,
                "relativePath": file_rel,
            })
            entries.append((file_rel[1:], node["files"][file_name]))
        for child in sorted(node["folders"], key=natural_key):
            add_folder(child, node["folders"][child], folder_id, rel)

    for name in sorted(tree["folders"], key=natural_key):
        add_folder(name, tree["folders"][name], LIBRARY_PARENT_ID, "")
    return items, entries


def zip_info(name, when, mode):
    info = zipfile.ZipInfo(name, when)
    info.create_system = 3
    info.external_attr = mode << 16
    info.compress_type = zipfile.ZIP_STORED
    return info


def normal_entries(node, above=""):
    entries = [(above + name, node["files"][name]) for name in sorted(node["files"], key=natural_key)]
    for name in sorted(node["folders"], key=natural_key):
        entries.append((f"{above}{name}/", None))
        entries += normal_entries(node["folders"][name], f"{above}{name}/")
    return entries


def noteful_manifest(items, now):
    manifest = {
        "appVersion": APP_VERSION,
        "appBuild": APP_BUILD,
        "packageFormatVersion": PACKAGE_FORMAT,
        "version": 1,
        "type": "dataExport",
        "createdAt": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items": items,
    }
    text = json.dumps(manifest, indent=2, ensure_ascii=False, separators=(",", " : "))
    return text.replace("/", "\\/").encode("utf-8")


def write_zip(tree, out, noteful, progress):
    if noteful:
        items, entries = make_items(tree)
        now = datetime.now(timezone.utc)
    else:
        entries = normal_entries(tree)
        now = datetime.now()
    size = sum(pdf.size for _, pdf in entries if pdf) or 1
    done = 0
    when = now.timetuple()[:6]
    unfinished = out.with_name(out.name + ".part")
    try:
        with zipfile.ZipFile(unfinished, "w", zipfile.ZIP_STORED) as z:
            if noteful:
                z.writestr(zip_info("archive.json", when, 0o100644), noteful_manifest(items, now))
            for name, pdf in entries:
                if pdf is None:
                    z.writestr(zip_info(name, when, 0o040755), b"")
                    continue
                info = zip_info(name, when, 0o100644)
                info.file_size = pdf.size
                short = name.rsplit("/", 1)[-1]
                try:
                    with pdf.open() as src, z.open(info, "w") as dst:
                        while True:
                            block = src.read(CHUNK)
                            if not block:
                                break
                            dst.write(block)
                            done += len(block)
                            progress(done / size, short)
                except DAMAGED:
                    raise Problem(f"\u201c{short}\u201d is damaged, so I stopped. "
                                  "Get a fresh copy of it and try again.")
        os.replace(unfinished, out)
    finally:
        if unfinished.exists():
            unfinished.unlink()


def clean_path(raw):
    return raw.strip().strip('"\u201c\u201d').strip()


def free_name(folder, name):
    out, n = folder / f"{name}.zip", 2
    while out.exists():
        out, n = folder / f"{name} ({n}).zip", n + 1
    return out


def plan(raw):
    raw = clean_path(raw)
    if not raw:
        return None
    source = Path(raw).expanduser().resolve()
    kind = kind_of(source) if source.exists() else "unknown"
    if kind == "unknown":
        return None
    if kind != "noteful":
        return kind, source.name, f"{source.name if kind == 'folder' else source.stem} Noteful.zip"
    with zipfile.ZipFile(source) as z:
        pdfs = [Pdf(zip_parts(i), 0, None) for i in z.infolist() if i.filename.lower().endswith(".pdf")]
    return kind, source.name, free_name(source.parent, normal_name(source, make_tree(pdfs))).name


def normal_name(source, tree):
    if len(tree["folders"]) == 1 and not tree["files"]:
        return f"{next(iter(tree['folders']))} from Noteful"
    return f"{source.stem} from Noteful"


def convert(raw, progress=lambda fraction, name: None):
    raw = clean_path(raw)
    if not raw:
        raise Problem("Paste the path of a zip, rar or folder first, or choose one.")
    source = Path(raw).expanduser().resolve()
    keep_open = []

    def tick():
        progress(0, None)
    try:
        if not source.exists():
            raise Problem(f"There's nothing at this path: {source}")
        kind = kind_of(source)
        if kind == "folder":
            label = source.name or "PDFs"
            pdfs, skipped = read_folder(source, keep_open, tick)
            top = (unicodedata.normalize("NFC", label),)
            for p in pdfs:
                p.parts = top + p.parts
            skipped = [(top + parts, why) for parts, why in skipped]
        elif kind == "noteful":
            label = source.stem
            pdfs, skipped = read_zip(source, label, keep_open, tick)
            if not pdfs:
                raise Problem("There are no PDFs in this Noteful zip. Share it from Noteful again "
                              "and choose PDF as the format.")
        else:
            label = source.stem
            pdfs, skipped = wrap(*read_archive(source, label, keep_open, tick), label)
        if not pdfs:
            raise Problem(f"There are no PDFs I can use in \u201c{source.name}\u201d.")

        tree = make_tree(pdfs)
        if kind == "noteful":
            out = free_name(source.parent, normal_name(source, tree))
        else:
            out = source.parent / f"{label} Noteful.zip"
        write_zip(tree, out, kind != "noteful", progress)
        return Result(out, kind != "noteful", tree, len(pdfs), skipped)
    except NotImplementedError:
        raise Problem("This zip uses a type of compression I can't read. "
                      "Extract it first and choose the folder.")
    except PermissionError as error:
        raise Problem(f"I'm not allowed to use {error.filename or source}. "
                      "Close it if it's open, or move the zip somewhere like Downloads.")
    except OSError as error:
        raise Problem(f"The computer stopped me: {error.strerror or error}.")
    finally:
        for f in reversed(keep_open):
            try:
                f.close()
            except OSError:
                pass


def count_files(node):
    return len(node["files"]) + sum(count_files(n) for n in node["folders"].values())


def plural(n, word="PDF"):
    return f"{n} {word}{'' if n == 1 else 's'}"


def run_text(paths):
    failed = False
    for raw in paths or [input("Zip, rar or folder: ")]:
        try:
            result = convert(raw)
        except Problem as error:
            failed = True
            print(f"\n{error}")
            continue
        print(f"\nMade: {result.out}\n{'For Noteful' if result.noteful else 'Normal zip'}, "
              f"{plural(result.total)}\n")

        def show(node, depth):
            for name in sorted(node["folders"], key=natural_key):
                child = node["folders"][name]
                print(f"{'  ' * depth}{name}: {plural(count_files(child))}")
                show(child, depth + 1)
        show(result.tree, 1)
        if result.skipped:
            print("\nLEFT OUT:")
            for parts, why in result.skipped:
                print(f"  {'/'.join(parts)} ({why})")
    return failed


def rgb(color):
    return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))


def png(width, height, rows, alpha):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6 if alpha else 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(r) for r in rows), 1))
            + chunk(b"IEND", b""))


def corner(size, radius, fill, behind, edge=None, thick=0):
    def cover(x, y, inset):
        r = radius - inset
        dx, dy = max(radius - x - 0.5, 0), max(radius - y - 0.5, 0)
        if dx and dy:
            return min(max(0.5 - ((dx * dx + dy * dy) ** 0.5 - r), 0), 1)
        return min(max(min(x, y) + 1 - inset, 0), 1)

    fill, behind, edge = rgb(fill), rgb(behind), rgb(edge or fill)
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            outer, inner = cover(x, y, 0), cover(x, y, thick)
            row.append(tuple(round((b * (1 - outer) + e * outer) * (1 - inner) + f * inner)
                             for f, b, e in zip(fill, behind, edge)))
        rows.append(row)
    return rows


def box_png(width, height, radius, fill, behind, edge=None, thick=0):
    size = min(int(radius) + 3, width // 2, height // 2)
    half = []
    for row in corner(size, radius, fill, behind, edge, thick):
        left = b"".join(bytes(p) for p in row)
        right = b"".join(bytes(p) for p in reversed(row))
        half.append(left + bytes(row[-1]) * (width - 2 * size) + right)
    return png(width, height, half + [half[-1]] * (height - 2 * size) + half[::-1], False)


def icon_png(width, height, shapes, scale):
    width, height = round(width * scale), round(height * scale)
    pixels = [[(0.0, 0.0, 0.0, 0.0)] * width for _ in range(height)]
    for shape in shapes:
        x, y, w, h, radius = (v * scale for v in shape[:5])
        color = rgb(shape[5])
        for py in range(max(int(y) - 1, 0), min(int(y + h) + 2, height)):
            qy = abs(py + 0.5 - y - h / 2) - h / 2 + radius
            for px in range(max(int(x) - 1, 0), min(int(x + w) + 2, width)):
                qx = abs(px + 0.5 - x - w / 2) - w / 2 + radius
                far = (qx * qx + qy * qy) ** 0.5 if qx > 0 and qy > 0 else max(qx, qy)
                cover = min(max(0.5 - far + radius, 0), 1)
                if cover:
                    old = pixels[py][px]
                    pixels[py][px] = tuple(c * cover + o * (1 - cover) for c, o in zip(color + (1.0,), old))
    rows = [b"".join(bytes(min(255, round(v / p[3])) if p[3] else 0 for v in p[:3]) + bytes((round(p[3] * 255),))
                     for p in row) for row in pixels]
    return png(width, height, rows, True)


def stroke(color, thick, *points):
    dots = []
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        steps = max(1, round(((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5 / 0.4))
        dots += [(x1 + (x2 - x1) * i / steps - thick / 2, y1 + (y2 - y1) * i / steps - thick / 2,
                  thick, thick, thick / 2, color) for i in range(steps + 1)]
    return dots


DESK = "#EEF1F7"
SHEET = "#FFFFFF"
TRAY = "#F4F6FB"
INK = "#17203A"
PENCIL = "#5A6580"
EDGE = "#DCE2EE"
RULE = "#C3CCDE"
BLUE = "#2F55D4"
BLUE_OVER = "#2647B8"
BLUE_DOWN = "#1E3A9A"
BLUE_SOFT = "#E6ECFC"
SLATE = "#7F8BA6"
MARKER = "#FFDD5C"
GREEN = "#17734A"
RED = "#B3261E"
AMBER = "#8A5300"

NORMAL_KINDS = {"zip": "Zip", "rar": "Rar", "7z": "7z", "folder": "Folder"}


def run_window(paths):
    import tkinter as tk
    from tkinter import filedialog, font as tkfont, ttk

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass

    root = tk.Tk()
    root.withdraw()
    root.title("Noteful zip converter")
    root.configure(bg=DESK)
    scale = max(1.0, root.winfo_fpixels("1i") / 96)

    def px(n):
        return round(n * scale)

    families = set(tkfont.families(root))
    base = next((f for f in ("Segoe UI", "SF Pro Text", "Helvetica Neue", "Inter", "Noto Sans",
                             "Open Sans", "DejaVu Sans") if f in families), "TkDefaultFont")
    strong = "Segoe UI Semibold" if "Segoe UI Semibold" in families else base

    def fnt(size, heavy=False):
        return tkfont.Font(root, family=strong if heavy else base, size=-px(size),
                           weight="bold" if heavy and strong == base else "normal")
    f_title, f_head = fnt(26, True), fnt(17, True)
    f_body, f_bold, f_small = fnt(14), fnt(14, True), fnt(13)

    keep = []

    def picture(data):
        keep.append(tk.PhotoImage(master=root, data=data))
        return keep[-1]

    def icon(width, height, *shapes):
        return picture(icon_png(width, height, shapes, scale))

    def control(name, width, behind, normal, **states):
        def draw(fill, edge=None, thick=0):
            return picture(box_png(px(width), px(64), 9 * scale, fill, behind, edge, thick * scale))
        order = ("disabled", "pressed", "active", "focus")
        style.element_create(name, "image", draw(*normal), *[(s, draw(*states[s])) for s in order if s in states],
                             border=px(12), padding=0, width=px(24), height=px(24), sticky="nsew")

    def sheet(parent, fill, behind, edge=None, radius=14):
        frame = tk.Frame(parent, bg=fill, highlightthickness=px(1) if edge else 0,
                         highlightbackground=edge or fill, highlightcolor=edge or fill)
        size = int(radius * scale) + 1
        rows = corner(size, radius * scale, fill, behind, edge, px(1) if edge else 0)
        for right in (0, 1):
            for low in (0, 1):
                part = [r[::-1] if right else r for r in (rows[::-1] if low else rows)]
                data = png(size, size, [b"".join(bytes(p) for p in r) for r in part], False)
                tk.Label(frame, image=picture(data), bd=0, highlightthickness=0, padx=0, pady=0).place(
                    relx=right, rely=low, anchor=("s" if low else "n") + ("e" if right else "w"),
                    bordermode="outside")
        return frame

    big_folder = icon(40, 40, (4, 7, 16, 12, 4, "#8FA5EE"), (4, 11, 32, 22, 4, "#8FA5EE"), (4, 15, 32, 19, 4, BLUE))
    big_zip = icon(40, 40, (6, 4, 28, 32, 5, SLATE), *[(18 + 2.6 * (i % 2 * 2 - 1) - 0.4, 4 + i * 3, 4.8, 2.2, 0.8,
                   "#FFFFFF") for i in range(6)], (16.2, 23, 7.6, 8, 2.4, "#FFFFFF"), (18.4, 26, 3.2, 3, 1.2, SLATE))
    big_book = icon(40, 40, (6, 4, 28, 32, 5, BLUE), (6, 4, 8, 32, 4, BLUE_DOWN), (11, 4, 3, 32, 0, BLUE),
                    (18, 12, 11, 2.4, 1.2, "#FFFFFF"), (18, 17, 11, 2.4, 1.2, "#FFFFFF"),
                    (18, 22, 7, 2.4, 1.2, MARKER))
    arrow = icon(34, 34, (2, 2, 30, 30, 15, MARKER), *stroke(INK, 2.2, (10.5, 17), (23, 17)),
                 *stroke(INK, 2.2, (18, 12), (23.2, 17), (18, 22)))
    icon_folder = icon(26, 20, (1, 2, 9, 8, 2.5, "#8FA5EE"), (1, 4.5, 18, 13, 3, "#8FA5EE"), (1, 7, 18, 10.5, 3, BLUE))
    lines = [(7, y, w, 1.4, 0.7, "#98A5C6") for y, w in ((6.4, 6), (9.4, 6), (12.4, 4))]
    icon_pdf = icon(26, 20, (3.5, 1.5, 13, 17, 2.5, "#98A5C6"), (4.7, 2.7, 10.6, 14.6, 1.6, SHEET), *lines)
    icon_out = icon(26, 20, (3.5, 1.5, 13, 17, 2.5, "#D79A3C"), (4.7, 2.7, 10.6, 14.6, 1.6, "#FFF6E6"),
                    (7, 9.3, 6, 1.6, 0.8, AMBER))
    root.iconphoto(True, big_book)

    style = ttk.Style(root)
    style.theme_use("clam")
    control("Main.box", 260, SHEET, (BLUE,), disabled=("#AEBBE2",), pressed=(BLUE_DOWN,), active=(BLUE_OVER,),
            focus=(BLUE, INK, 2))
    control("Side.box", 260, SHEET, (SHEET, RULE, 1), disabled=(SHEET, "#E3E7F0", 1), pressed=(BLUE_SOFT, BLUE, 1),
            active=("#F4F6FC", "#98A5C6", 1), focus=(SHEET, BLUE, 2))
    control("Path.box", 720, SHEET, (SHEET, RULE, 1), focus=(SHEET, BLUE, 2))
    for kind, color, font, pad in (("Main", "#FFFFFF", f_bold, 22), ("Side", INK, f_body, 16)):
        style.layout(f"{kind}.TButton", [(f"{kind}.box", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": ""})]})]})])
        style.configure(f"{kind}.TButton", background=SHEET, foreground=color, font=font,
                        padding=(px(pad), px(11 if kind == "Main" else 9)), borderwidth=0)
        style.map(f"{kind}.TButton", background=[("", SHEET)],
                  foreground=[("disabled", "#FFFFFF" if kind == "Main" else "#9AA3B8")])
    style.layout("Path.TEntry", [("Path.box", {"sticky": "nsew", "children": [
        ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
    style.configure("Path.TEntry", background=SHEET, foreground=INK, insertcolor=INK, insertwidth=px(2),
                    selectbackground=BLUE, selectforeground="#FFFFFF", padding=(px(13), px(11)))
    style.map("Path.TEntry", background=[("", SHEET)], foreground=[("disabled", PENCIL)])

    style.element_create("Files.indicator", "image", icon(20, 20, *stroke(PENCIL, 1.7, (8, 6), (12, 10), (8, 14))),
                         ("user2", icon(20, 20)), ("user1", icon(20, 20, *stroke(PENCIL, 1.7, (6, 8), (10, 12), (14, 8)))),
                         sticky="w")
    style.layout("Files.Treeview.Item", [("Treeitem.padding", {"sticky": "nsew", "children": [
        ("Files.indicator", {"side": "left", "sticky": ""}), ("Treeitem.image", {"side": "left", "sticky": ""}),
        ("Treeitem.text", {"sticky": "nsew"})]})])
    style.layout("Files.Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    style.configure("Files.Treeview", background=SHEET, fieldbackground=SHEET, foreground=INK, font=f_body,
                    rowheight=px(32), borderwidth=0, indent=px(22))
    style.map("Files.Treeview", background=[("selected", BLUE_SOFT)], foreground=[("selected", INK)])

    def thumb(color):
        return picture(box_png(px(10), px(900), 5 * scale - 0.5, color, SHEET))
    style.element_create("Files.thumb", "image", thumb(RULE), ("active", thumb("#98A5C6")), border=px(5) + 1,
                         padding=0, width=px(10), height=px(28), sticky="ns")
    style.layout("Files.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
        ("Files.thumb", {"expand": "1", "sticky": "nsew"})]})])
    style.configure("Files.Vertical.TScrollbar", troughcolor=SHEET, background=SHEET, bordercolor=SHEET,
                    lightcolor=SHEET, darkcolor=SHEET, borderwidth=0, troughborderwidth=0)

    def text(parent, words, font, color, **more):
        return tk.Label(parent, text=words, font=font, fg=color, bg=parent["bg"], anchor="w", justify="left",
                        padx=0, pady=0, bd=0, **more)

    def group(parent):
        return tk.Frame(parent, bg=parent["bg"])

    margin = px(26)
    page = tk.Frame(root, bg=DESK)
    page.pack(fill="both", expand=True, padx=margin, pady=(px(22), margin))
    title = group(page)
    title.pack(fill="x")
    swipe = picture(box_png(f_title.measure("Noteful") + px(16), f_title.metrics("linespace") + px(2), 6 * scale,
                            MARKER, DESK))
    tk.Label(title, text="Noteful", image=swipe, compound="center", font=f_title, fg=INK, bg=DESK, bd=0,
             padx=0, pady=0).pack(side="left")
    text(title, "zip converter", f_title, INK).pack(side="left", padx=(px(8), 0))
    text(page, "Makes zips Noteful can import, and turns Noteful\u2019s zips back into normal ones.",
         f_body, PENCIL).pack(fill="x", pady=(px(7), px(16)))

    form = sheet(page, SHEET, DESK, EDGE)
    form.pack(fill="x")
    inside = group(form)
    inside.pack(fill="x", padx=px(20), pady=px(18))
    text(inside, "Path of the zip, rar or folder", f_bold, INK).pack(fill="x")
    path = tk.StringVar(root)
    entry = ttk.Entry(inside, textvariable=path, style="Path.TEntry", font=f_body)
    entry.pack(fill="x", pady=px(8))
    row = group(inside)
    row.pack(fill="x")
    pick_file = ttk.Button(row, text="Choose file", style="Side.TButton")
    pick_file.pack(side="left")
    pick_folder = ttk.Button(row, text="Choose folder", style="Side.TButton")
    pick_folder.pack(side="left", padx=(px(8), px(14)))
    text(row, "or right-click the file, Copy as path, and paste" if os.name == "nt" else "or paste the path above",
         f_small, PENCIL).pack(side="left")

    tray = sheet(inside, TRAY, SHEET, radius=12)
    tray.pack(fill="x", pady=(px(16), 0))
    strip = group(tray)
    strip.pack(fill="x", padx=px(14), pady=px(13))
    strip.columnconfigure((0, 2), weight=1, uniform="side")

    def side(column):
        block = group(strip)
        block.grid(row=0, column=column, sticky="ew")
        art = tk.Label(block, bg=TRAY, bd=0, padx=0, pady=0)
        art.pack(side="left", padx=(0, px(10)))
        name = text(block, "", f_bold, INK, width=1)
        name.pack(fill="x")
        note = text(block, "", f_small, PENCIL, width=1)
        note.pack(fill="x", pady=(px(1), 0))
        name.full = ""
        name.bind("<Configure>", lambda event: shorten(name))
        return art, name, note

    def shorten(label):
        words, room = label.full, label.winfo_width()
        if room > 1 and f_bold.measure(words) > room:
            low, high = 1, len(words)
            while low < high:
                mid = (low + high + 1) // 2
                cut = words[:mid - mid // 2] + "\u2026" + words[len(words) - mid // 2:]
                low, high = (mid, high) if f_bold.measure(cut) <= room else (low, mid - 1)
            words = words[:low - low // 2] + "\u2026" + words[len(words) - low // 2:]
        if label["text"] != words:
            label.configure(text=words)

    before, after = side(0), side(2)
    tk.Label(strip, image=arrow, bg=TRAY, bd=0).grid(row=0, column=1, padx=px(14))

    def show_side(which, art, name, note):
        which[0].configure(image=art)
        which[1].full = name
        shorten(which[1])
        which[2].configure(text=note)

    gap = tk.Frame(inside, bg=SHEET, height=px(16))
    gap.pack(fill="x")
    track = tk.Frame(gap, bg=BLUE_SOFT)
    bar = tk.Frame(track, bg=BLUE)

    def advance(fraction):
        bar.place(relx=0, rely=0, relheight=1, relwidth=min(max(fraction, 0), 1))
    foot = group(inside)
    foot.pack(fill="x")
    go = ttk.Button(foot, text="Make Noteful zip", style="Main.TButton")
    go.pack(side="right", padx=(px(16), 0))
    status = text(foot, "", f_body, PENCIL, width=1)
    status.pack(side="left", fill="x", expand=True)

    result_card = sheet(page, SHEET, DESK, EDGE)
    body = group(result_card)
    body.pack(fill="both", expand=True, padx=px(20), pady=px(18))
    top = group(body)
    top.pack(fill="x")
    reveal = ttk.Button(top, text="Show in folder", style="Side.TButton")
    reveal.pack(side="right", padx=(px(12), 0))
    head = text(top, "", f_head, GREEN, width=1)
    head.pack(fill="x")
    detail = text(top, "", f_body, PENCIL, width=1)
    detail.pack(fill="x", pady=(px(2), 0))
    listing = group(body)
    listing.pack(fill="both", expand=True, pady=(px(12), 0))
    listing.columnconfigure(0, weight=1)
    listing.rowconfigure(0, weight=1)
    listing.columnconfigure(1, minsize=px(16))
    files = ttk.Treeview(listing, style="Files.Treeview", show="tree", columns=("note",), selectmode="browse")
    files.column("#0", width=px(300), stretch=True)
    files.column("note", width=px(130), anchor="e", stretch=False)
    files.tag_configure("out", foreground=AMBER)
    files.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(listing, style="Files.Vertical.TScrollbar", command=files.yview)

    def scrolled(first, last):
        scroll.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            scroll.grid_remove()
        else:
            scroll.grid(row=0, column=1, sticky="nse")
    files.configure(yscrollcommand=scrolled)

    messages = queue.Queue()
    state = {"thread": None, "stop": False, "out": None, "timer": None, "latest": None, "shown": None,
             "waiting": 0, "asked": 0, "nodes": {}}

    def say(words, color=PENCIL):
        status.configure(text=words, fg=color, wraplength=0, height=1)
        if color != PENCIL:
            root.update_idletasks()
            room = max(status.winfo_width(), px(200))
            status.configure(wraplength=room, height=0)

    def fit():
        root.update_idletasks()
        if root.state() != "normal":
            return
        need = page.winfo_reqheight() + px(22) + margin
        room = root.winfo_screenheight() - px(90)
        height = min(max(need, root.winfo_height()) if result_card.winfo_manager() else need, room)
        if height != root.winfo_height():
            y = max(0, min(root.winfo_y(), room - height))
            root.geometry(f"{root.winfo_width()}x{height}+{root.winfo_x()}+{y}")

    def listen():
        while True:
            try:
                kind, *rest = messages.get_nowait()
            except queue.Empty:
                break
            state["waiting"] -= 1
            {"peek": peeked, "problem": failed, "done": finish}[kind](*rest)
        latest = state["latest"]
        if latest and latest != state["shown"]:
            state["shown"] = latest
            advance(latest[0])
            if latest[1]:
                status.configure(text=f"Adding {latest[1]}")
        if state["waiting"]:
            root.after(50, listen)

    def expect(job, *args):
        state["waiting"] += 1
        thread = threading.Thread(target=job, args=args, daemon=True)
        thread.start()
        if state["waiting"] == 1:
            root.after(50, listen)
        return thread

    def typed(*_):
        if state["timer"]:
            root.after_cancel(state["timer"])
        state["timer"] = root.after(150, look)

    def look():
        state["timer"] = None
        state["asked"] += 1
        expect(peek, path.get(), state["asked"])

    def peek(raw, number):
        try:
            found = plan(raw)
        except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
            found = None
        messages.put(("peek", number, found))

    def peeked(number, found):
        if number != state["asked"] or not go.instate(["!disabled"]):
            return
        if not found:
            idle()
            return
        kind, name, out = found
        back = kind == "noteful"
        show_side(before, big_book if back else big_folder if kind == "folder" else big_zip, name,
                  "Shared from Noteful" if back else NORMAL_KINDS[kind])
        show_side(after, big_zip if back else big_book, out,
                  "Normal zip, opens anywhere" if back else "Opens in Noteful")
        go.configure(text="Make normal zip" if back else "Make Noteful zip")
        say("The original won\u2019t be changed.")

    def idle():
        show_side(before, big_zip, "Your file", "Zip, rar or folder of PDFs")
        show_side(after, big_book, "Noteful zip", "With the folders kept")
        go.configure(text="Make Noteful zip")
        say("The original won\u2019t be changed.")

    def busy(on):
        for widget in (go, pick_file, pick_folder, entry):
            widget.state(["disabled" if on else "!disabled"])
        if on:
            track.place(relx=0, rely=0.5, relwidth=1, anchor="w", height=px(4))
        else:
            track.place_forget()

    def work(raw):
        def progress(fraction, name):
            if state["stop"]:
                raise Cancelled
            state["latest"] = (fraction, name)
        try:
            messages.put(("done", convert(raw, progress)))
        except Cancelled:
            pass
        except Problem as error:
            messages.put(("problem", str(error)))
        except Exception as error:
            messages.put(("problem", f"Something unexpected went wrong: {error!r}"))

    def start(event=None):
        if state["thread"] and state["thread"].is_alive():
            return
        state["latest"] = state["shown"] = None
        advance(0)
        busy(True)
        say("Opening the files")
        if result_card.winfo_manager():
            files.delete(*files.get_children())
            head.configure(text="Working on it", fg=INK)
            detail.configure(text="")
            reveal.state(["disabled"])
        state["thread"] = expect(work, path.get())

    def failed(words):
        state["latest"] = None
        busy(False)
        result_card.pack_forget()
        say(words, RED)
        fit()
        entry.focus_set()

    def finish(result):
        state["latest"] = None
        busy(False)
        state["out"] = result.out
        say("The original wasn\u2019t changed.")
        show_side(after, big_book if result.noteful else big_zip, result.out.name,
                  "Opens in Noteful" if result.noteful else "Normal zip, opens anywhere")
        head.configure(text=f"{plural(result.total)} ready to import" if result.noteful
                       else f"{plural(result.total)} in a normal zip", fg=GREEN)
        detail.configure(text=f"Saved as \u201c{result.out.name}\u201d, next to the original.")
        reveal.state(["!disabled"])
        files.delete(*files.get_children())
        state["nodes"] = {}
        if result.skipped:
            out = files.insert("", "end", text=" Left out", image=icon_out, open=True, tags=("out",),
                               values=(plural(len(result.skipped), "file"),))
            for parts, why in result.skipped:
                files.insert(out, "end", text=f" {' / '.join(parts[-2:])}", image=icon_out, values=(why,),
                             tags=("out",))
        fill("", result.tree)
        for item in files.get_children():
            if item in state["nodes"]:
                files.item(item, open=True)
                opened(item=item)
        rows = sum(1 + len(files.get_children(i)) for i in files.get_children())
        files.configure(height=min(max(rows, 6), 9))
        if not result_card.winfo_manager():
            result_card.pack(fill="both", expand=True, pady=(px(14), 0))
        fit()

    def fill(parent, node):
        for name in sorted(node["files"], key=natural_key):
            files.insert(parent, "end", text=f" {name}", image=icon_pdf)
        for name in sorted(node["folders"], key=natural_key):
            child = node["folders"][name]
            item = files.insert(parent, "end", text=f" {name}", image=icon_folder,
                                values=(plural(count_files(child)),))
            state["nodes"][item] = child
            files.insert(item, "end")

    def opened(event=None, item=None):
        item = item or files.focus()
        node = state["nodes"].pop(item, None)
        if node:
            files.delete(*files.get_children(item))
            fill(item, node)

    def choose(folder):
        picked = filedialog.askdirectory(parent=root, title="Choose the course folder") if folder else \
            filedialog.askopenfilename(parent=root, title="Choose a zip or rar", filetypes=[
                ("Zip and rar files", "*.zip *.rar *.7z"), ("All files", "*.*")])
        if picked:
            path.set(os.path.normpath(picked))
            entry.icursor("end")
            entry.xview_moveto(1)
            go.focus_set()

    def show_file():
        out = state["out"]
        if os.name == "nt":
            subprocess.Popen(f'explorer /select,"{out}"')
        else:
            subprocess.Popen(["open", "-R", str(out)] if sys.platform == "darwin"
                             else ["xdg-open", str(out.parent)])

    def shortcuts(event):
        action = {86: "<<Paste>>", 67: "<<Copy>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}.get(event.keycode)
        if os.name == "nt" and action and not (event.keysym.isascii() and len(event.keysym) == 1):
            entry.event_generate(action)
            return "break"
        return None

    def close():
        state["stop"] = True
        if state["thread"]:
            state["thread"].join(3)
        root.destroy()

    pick_file.configure(command=lambda: choose(False))
    pick_folder.configure(command=lambda: choose(True))
    go.configure(command=start)
    reveal.configure(command=show_file)
    files.bind("<<TreeviewOpen>>", opened)
    entry.bind("<Return>", start)
    entry.bind("<Control-KeyPress>", shortcuts)
    go.bind("<Return>", start)
    path.trace_add("write", typed)
    root.protocol("WM_DELETE_WINDOW", close)

    idle()
    root.update_idletasks()
    width, height = px(640), page.winfo_reqheight() + px(22) + margin
    x = max(0, (root.winfo_screenwidth() - width) // 2)
    y = max(0, (root.winfo_screenheight() - height) // 3)
    root.geometry(f"{width}x{height}+{x}+{y}")
    root.minsize(px(580), height)
    if paths:
        path.set(paths[0])
        entry.icursor("end")
    root.deiconify()
    entry.focus_set()
    root.mainloop()


def main():
    args = sys.argv[1:]
    if "--text" not in args:
        try:
            import tkinter
        except ImportError:
            print("This Python has no window support, so I'll ask here instead.")
        else:
            run_window(args)
            return False
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    return run_text([a for a in args if a != "--text"])


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
