"""Check extensions and file signatures without a platform-specific media library."""

from xml.etree import ElementTree

# The extension must match the signature. Never trust a name like "notes.jpg" alone.
SIGNATURES = {
    "pdf": b"%PDF-",
    "png apng": b"\x89PNG\r\n\x1a\n",
    "jpg jpeg jfif": b"\xff\xd8\xff",
    "gif": (b"GIF87a", b"GIF89a"),
    "tif tiff dng cr2 nef arw": (b"II*\0", b"MM\0*"),
    "orf": (b"IIRO", b"IIRS", b"MMOR"),
    "rw2": b"IIU\0",
    "raf": b"FUJIFILMCCD-RAW",
    "ico": b"\0\0\x01\0",
    "psd": b"8BPS",
    "jxl": (b"\xff\x0a", b"\0\0\0\x0cJXL "),
    "mp2 mp3": (b"ID3", b"\xff\xfb", b"\xff\xfa", b"\xff\xf3", b"\xff\xf2", b"\xff\xfd"),
    "flac": b"fLaC",
    "ogg oga ogv opus": b"OggS",
    "aac": (b"\xff\xf1", b"\xff\xf9", b"ADIF"),
    "mid midi": b"MThd",
    "amr": b"#!AMR",
    "ac3": b"\x0b\x77",
    "caf": b"caff",
    "mkv webm": b"\x1aE\xdf\xa3",
    "wma wmv": bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"),
    "flv": b"FLV\x01",
    "mpg mpeg": (b"\0\0\x01\xba", b"\0\0\x01\xb3"),
}
MAGIC = {ext: prefix for names, prefix in SIGNATURES.items() for ext in names.split()}
RIFF = {"webp": b"WEBP", "wav": b"WAVE", "wave": b"WAVE", "avi": b"AVI "}
MP4 = "mp4 m4a m4v mov qt 3g2 3gp avif heic heif".split()
EXTENSIONS = set(MAGIC) | set(RIFF) | set(MP4) | {"aif", "aiff", "mts", "m2ts", "svg", "bmp"}


def valid_media(path):
    with path.open("rb") as stream:
        return matches_signature(stream, path.suffix[1:].lower())


def matches_signature(stream, ext):
    head = stream.read(512)
    if ext == "svg":
        data = head + stream.read(16 * 1024 * 1024)
        if len(data) > 16 * 1024 * 1024 or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            return False
        try:
            root = ElementTree.fromstring(data.decode("utf-8"))
            return root.tag == "{http://www.w3.org/2000/svg}svg"
        except (ElementTree.ParseError, UnicodeError, ValueError):
            return False
    if ext == "bmp":
        return head.startswith(b"BM") and len(head) >= 26 and head[6:10] == bytes(4)
    if ext in MAGIC:
        return head.startswith(MAGIC[ext])
    if ext in RIFF:
        return head.startswith(b"RIFF") and head[8:12] == RIFF[ext]
    if ext in MP4:
        if ext in ("mov", "qt") and head[4:8] in (b"moov", b"mdat", b"wide"):
            return True
        return head[4:8] == b"ftyp" and head[8:12].lower().startswith(
            (b"iso", b"mp4", b"m4", b"3g", b"qt  ", b"avc", b"he", b"avi", b"mif1", b"msf1", b"dash")
        )
    if ext in ("aif", "aiff"):
        return head.startswith(b"FORM") and head[8:12] in (b"AIFF", b"AIFC")
    if ext in ("m2ts", "mts"):
        return head[4:389:192] == b"GGG" or head[:377:188] == b"GGG"
    return False
