"""提出ファイル（画像・PDF）から付帯情報（EXIF・メタデータ・能動的な内容）を消す。"""

from io import BytesIO

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject

from jtk.errors import JtkError


class UnsupportedMedia(JtkError):
    """扱えないファイル。行番号は呼ぶ側が付ける。文には形式名だけを入れる。"""

    def __init__(self, kind: str):
        super().__init__(f"{kind} は扱えません")
        self.kind = kind


_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1")


def scrub(data: bytes) -> tuple[bytes, str]:
    """形式を中身から判定し、付帯情報を消したバイト列と拡張子を返す。"""
    if data.startswith(b"%PDF-"):
        return _scrub_pdf(data), "pdf"
    if data.startswith(b"\xff\xd8\xff"):
        return _scrub_image(data, "JPEG"), "jpg"
    if data.startswith(b"\x89PNG"):
        return _scrub_image(data, "PNG"), "png"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS:
        raise UnsupportedMedia("HEIC")
    raise UnsupportedMedia("不明な形式")


def _scrub_image(data: bytes, fmt: str) -> bytes:
    try:
        img = Image.open(BytesIO(data))
        img.load()
        icc = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)  # 向きを画素に反映してから EXIF を捨てる
        transparency = img.info.get("transparency")
        # Pillow は保存時に info の comment / exif / xmp などを書き戻すので、全部捨てる
        img.info.clear()
        if transparency is not None:
            img.info["transparency"] = transparency
        out = BytesIO()
        kwargs = {"quality": 95} if fmt == "JPEG" else {}
        if icc:
            kwargs["icc_profile"] = icc
        img.save(out, fmt, **kwargs)
    except Exception:
        raise UnsupportedMedia("開けない画像") from None
    return out.getvalue()


def _scrub_pdf(data: bytes) -> bytes:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise UnsupportedMedia("パスワード付きの PDF")
        writer = PdfWriter()
        for page in reader.pages:
            # 複製前に読み取り側で除く（複製後だと、孤立した旧オブジェクトも書き出される）
            page.pop("/AA", None)
            page.pop("/Metadata", None)
            _drop_annotation_actions(page)
            _drop_xobject_metadata(page, set())
            writer.add_page(page)
        # pypdf が既定で付ける Info（/Producer）も持たせない
        writer._root_object.pop("/Info", None)
        writer._info = None
        out = BytesIO()
        writer.write(out)
    except UnsupportedMedia:
        raise
    except Exception:
        raise UnsupportedMedia("開けない PDF") from None
    return out.getvalue()


_DROP_SUBTYPES = ("/FileAttachment", "/Sound", "/Movie", "/RichMedia", "/Screen")


def _drop_annotation_actions(page) -> None:
    kept = ArrayObject()
    for ref in page.get("/Annots") or []:
        annot = ref.get_object()
        if annot.get("/Subtype") in _DROP_SUBTYPES:
            continue
        for key in ("/A", "/AA"):
            if key in annot:
                del annot[NameObject(key)]
        kept.append(ref)
    if "/Annots" in page:
        page[NameObject("/Annots")] = kept


def _drop_xobject_metadata(holder, seen: set) -> None:
    """ページ・フォーム XObject の Resources から辿れる XObject の /Metadata (XMP) を除く。"""
    res = holder.get("/Resources")
    xobjects = res.get_object().get("/XObject") if res is not None else None
    if xobjects is None:
        return
    for ref in xobjects.get_object().values():
        obj = ref.get_object()
        key = getattr(ref, "idnum", id(obj))
        if key in seen:
            continue
        seen.add(key)
        obj.pop("/Metadata", None)
        if obj.get("/Subtype") == "/Form":
            _drop_xobject_metadata(obj, seen)
