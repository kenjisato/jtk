"""提出ファイル（画像・PDF）から付帯情報（EXIF・メタデータ・能動的な内容）を消す。"""

import logging
import warnings
from io import BytesIO

from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject, StreamObject

from jtk.errors import JtkError


class UnsupportedMedia(JtkError):
    """扱えないファイル。行番号は呼ぶ側が付ける。文には形式名だけを入れる。"""

    def __init__(self, kind: str):
        super().__init__(f"Unsupported file ({kind})")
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
    raise UnsupportedMedia("unknown format")


def _scrub_image(data: bytes, fmt: str) -> bytes:
    try:
        with warnings.catch_warnings():
            # 上限は上げない。上限を超えたら警告ではなく止める
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(BytesIO(data))
            img.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise UnsupportedMedia("image too large") from None
    except Exception:
        raise UnsupportedMedia("image that cannot be opened") from None
    try:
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
        raise UnsupportedMedia("image that cannot be opened") from None
    return out.getvalue()


def _scrub_pdf(data: bytes) -> bytes:
    # pypdf の警告はファイル中の文字列をそのまま出すことがあるので、ERROR 未満は黙らせる
    logger = logging.getLogger("pypdf")
    level = logger.level
    logger.setLevel(logging.ERROR)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return _scrub_pdf_quiet(data)
    finally:
        logger.setLevel(level)


def _scrub_pdf_quiet(data: bytes) -> bytes:
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            raise UnsupportedMedia("password-protected PDF")
        writer = PdfWriter()
        for page in reader.pages:
            # 複製前に読み取り側で除く（複製後だと、孤立した旧オブジェクトも書き出される）
            page.pop("/AA", None)
            for key in ("/Metadata", "/PieceInfo", "/LastModified"):
                page.pop(key, None)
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
        raise UnsupportedMedia("PDF that cannot be opened") from None
    return out.getvalue()


_DROP_SUBTYPES = ("/FileAttachment", "/Sound", "/Movie", "/RichMedia", "/Screen")
# 注釈の作者名・日時・識別子。/Contents（注釈の本文）は残す
_ANNOT_KEYS = ("/A", "/AA", "/T", "/RC", "/NM", "/M", "/CreationDate", "/Subj")
_WIDGET_KEYS = ("/TU", "/TM")


def _drop_annotation_actions(page) -> None:
    kept = ArrayObject()
    for ref in page.get("/Annots") or []:
        annot = ref.get_object()
        if annot.get("/Subtype") in _DROP_SUBTYPES:
            continue
        _drop_annotation_keys(annot)
        popup = annot.get("/Popup")
        if popup is not None:  # /Annots に無いポップアップも書き出されるので同じく消す
            _drop_annotation_keys(popup.get_object())
        if annot.get("/Subtype") == "/Widget":
            parent = annot.get("/Parent")
            seen = set()
            while parent is not None and id(parent.get_object()) not in seen:
                field = parent.get_object()
                seen.add(id(field))
                for key in ("/T", *_WIDGET_KEYS):
                    field.pop(key, None)
                parent = field.get("/Parent")
        # 画像のスタンプなどは、見た目 (/AP) のフォームの中に JPEG を持つ
        for appearance in (annot.get("/AP") or {}).values():
            appearance = appearance.get_object()
            streams = [appearance] if isinstance(appearance, StreamObject) else [
                s.get_object() for s in appearance.values()
            ]
            for stream in streams:
                stream.pop("/Metadata", None)
                stream.pop("/PieceInfo", None)
                _drop_xobject_metadata(stream, set())
        kept.append(ref)
    if "/Annots" in page:
        page[NameObject("/Annots")] = kept


def _drop_annotation_keys(annot) -> None:
    keys = _ANNOT_KEYS + (_WIDGET_KEYS if annot.get("/Subtype") == "/Widget" else ())
    for key in keys:
        annot.pop(key, None)


def _drop_xobject_metadata(holder, seen: set) -> None:
    """ページ・フォーム XObject の Resources から辿れる XObject の付帯情報を除く。

    /Metadata (XMP) を除き、フォームは /PieceInfo も除き、JPEG の画像は APP 区間を除く。
    """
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
            obj.pop("/PieceInfo", None)
            obj.pop("/LastModified", None)
            _drop_xobject_metadata(obj, seen)
        elif obj.get("/Subtype") == "/Image" and _is_dct(obj.get("/Filter")):
            # pypdf は JPEG をそのまま写すので、EXIF（GPS を含む）が残る。再圧縮せずに区間だけ除く
            StreamObject.set_data(obj, _strip_jpeg_segments(obj._data))


def _is_dct(filt) -> bool:
    # 複数のフィルタを重ねたもの（最後が DCTDecode）は扱わない
    if isinstance(filt, ArrayObject):
        return len(filt) == 1 and filt[0] == "/DCTDecode"
    return filt == "/DCTDecode"


_ICC = b"ICC_PROFILE\x00"


def _keep_jpeg_segment(marker: int, payload: bytes) -> bool:
    if marker == 0xE0:  # APP0: JFIF だけ残す
        return payload.startswith(b"JFIF\x00")
    if marker == 0xE2:  # APP2: ICC だけ残す（FPXR などは除く）
        return payload.startswith(_ICC)
    if marker == 0xEE:  # APP14: Adobe（CMYK の解釈に要る）
        return payload.startswith(b"Adobe")
    # ほかの APPn（Exif / XMP / Photoshop・IPTC など）と COM は除く
    return not (0xE0 <= marker <= 0xEF or marker == 0xFE)


def _strip_jpeg_segments(data: bytes) -> bytes:
    """付帯情報の区間を除く。画像データには触らない。

    SOS の後ろも、走査の間の区間（プログレッシブ）を同じ規則でたどり、最初の EOI で終える。
    EOI より後ろ（MPO の副画像・付け足された JPEG）は捨てる。EOI が無いものは開けない扱い。
    """
    if not data.startswith(b"\xff\xd8"):
        raise UnsupportedMedia("PDF that cannot be opened")
    out = bytearray(data[:2])
    i = 2
    while True:
        if i + 2 > len(data) or data[i] != 0xFF:
            raise UnsupportedMedia("PDF that cannot be opened")
        while i + 1 < len(data) and data[i + 1] == 0xFF:  # 詰め物の 0xFF
            i += 1
        marker = data[i + 1]
        if marker == 0xD9:  # EOI: ここまで
            out += b"\xff\xd9"
            return bytes(out)
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:  # 長さを持たないマーカー
            out += data[i:i + 2]
            i += 2
            continue
        if i + 4 > len(data):
            raise UnsupportedMedia("PDF that cannot be opened")
        length = int.from_bytes(data[i + 2:i + 4], "big")
        end = i + 2 + length
        if length < 2 or end > len(data):
            raise UnsupportedMedia("PDF that cannot be opened")
        if _keep_jpeg_segment(marker, data[i + 4:end]):
            out += data[i:end]
        i = end
        if marker == 0xDA:  # 走査データ: 0xFF の次が 00（詰め）か RSTn なら続き、それ以外はマーカー
            j = i
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= len(data):
                    raise UnsupportedMedia("PDF that cannot be opened")
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7:
                    j += 2
                elif nxt == 0xFF:
                    j += 1
                else:
                    break
            out += data[i:j]
            i = j
