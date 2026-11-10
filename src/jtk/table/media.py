"""提出ファイル（画像・PDF）から付帯情報（EXIF・メタデータ・能動的な内容）を消す。"""

from io import BytesIO

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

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
            new = writer.add_page(page)
            new.pop("/AA", None)
            _drop_annotation_actions(new)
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


def _drop_annotation_actions(page) -> None:
    for ref in page.get("/Annots") or []:
        annot = ref.get_object()
        for key in ("/A", "/AA"):
            if key in annot:
                del annot[NameObject(key)]
