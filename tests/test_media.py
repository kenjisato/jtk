from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    StreamObject,
    TextStringObject,
)

from jtk.table.media import UnsupportedMedia, scrub


def _jpeg_with_exif() -> bytes:
    img = Image.new("RGB", (10, 20), "red")
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: 90 度回転
    exif[0x010F] = "FictionalMaker"  # Make
    exif[0x8825] = {1: "N", 2: (35.0, 0.0, 0.0)}  # GPS
    buf = BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def test_jpeg_exif_removed_and_orientation_applied():
    src = _jpeg_with_exif()
    assert Image.open(BytesIO(src)).getexif()
    out, ext = scrub(src)
    assert ext == "jpg"
    img = Image.open(BytesIO(out))
    assert not img.getexif()
    assert img.size == (20, 10)
    assert "exif" not in img.info and "xmp" not in img.info
    assert b"FictionalMaker" not in out


def test_png_text_chunks_removed_icc_kept():
    from PIL import ImageCms

    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    info = PngImagePlugin.PngInfo()
    info.add_text("Author", "Fictional Person")
    info.add_text("Comment", "日本語のメモ", zip=False)
    info.add_text("Zipped", "zzz", zip=True)
    buf = BytesIO()
    Image.new("RGB", (4, 4), "blue").save(buf, "PNG", pnginfo=info, icc_profile=icc)
    assert Image.open(BytesIO(buf.getvalue())).text
    out, ext = scrub(buf.getvalue())
    assert ext == "png"
    img = Image.open(BytesIO(out))
    assert not img.text
    assert img.info.get("icc_profile") == icc


def _png_of(mode: str) -> bytes:
    img = Image.new("RGBA", (4, 4), (1, 2, 3, 128))
    if mode == "P":
        img = Image.new("RGB", (4, 4), "green").convert("P")
    buf = BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_png_rgba_and_palette_keep_mode():
    for mode in ("RGBA", "P"):
        assert Image.open(BytesIO(scrub(_png_of(mode))[0])).mode == mode


def test_cmyk_jpeg_ok():
    buf = BytesIO()
    Image.new("CMYK", (4, 4), (0, 0, 0, 0)).save(buf, "JPEG")
    out, ext = scrub(buf.getvalue())
    assert ext == "jpg"
    assert Image.open(BytesIO(out)).mode == "CMYK"


def _js(code: str = "app.alert(1)") -> DictionaryObject:
    return DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject(code),
        }
    )


def _pdf() -> bytes:
    w = PdfWriter()
    page = w.add_blank_page(100, 100)
    page[NameObject("/AA")] = DictionaryObject({NameObject("/O"): _js()})
    link = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Link"),
            NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (0, 0, 10, 10)]),
            NameObject("/A"): _js(),
        }
    )
    page[NameObject("/Annots")] = ArrayObject([w._add_object(link)])
    w.add_metadata({"/Author": "Fictional Person", "/Title": "Secret"})
    root = w._root_object
    root[NameObject("/OpenAction")] = _js()
    root[NameObject("/AA")] = DictionaryObject({NameObject("/WC"): _js()})
    root[NameObject("/Metadata")] = w._add_object(
        DictionaryObject({NameObject("/Type"): NameObject("/Metadata")})
    )
    ef = DictionaryObject(
        {NameObject("/Type"): NameObject("/EmbeddedFile")}
    )
    root[NameObject("/Names")] = DictionaryObject(
        {
            NameObject("/JavaScript"): DictionaryObject(),
            NameObject("/EmbeddedFiles"): w._add_object(ef),
        }
    )
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def test_pdf_metadata_and_active_content_removed():
    src = _pdf()
    assert b"/JavaScript" in src and b"Fictional Person" in src
    out, ext = scrub(src)
    r = PdfReader(BytesIO(out))
    assert ext == "pdf" and len(r.pages) == 1
    assert not r.metadata
    root = r.trailer["/Root"]
    for key in ("/Metadata", "/OpenAction", "/AA", "/Names"):
        assert key not in root
    assert "/AA" not in r.pages[0]
    assert b"/JavaScript" not in out and b"/EmbeddedFile" not in out
    assert b"Fictional Person" not in out


def test_encrypted_pdf_rejected():
    w = PdfWriter()
    w.add_blank_page(10, 10)
    w.encrypt("pw")
    buf = BytesIO()
    w.write(buf)
    with pytest.raises(UnsupportedMedia) as e:
        scrub(buf.getvalue())
    assert "パスワード" in e.value.kind


def test_heic_and_garbage_rejected():
    for data in (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 32, b"not an image"):
        with pytest.raises(UnsupportedMedia) as e:
            scrub(data)
        assert str(e.value) == f"{e.value.kind} は扱えません"


def test_truncated_image_rejected():
    with pytest.raises(UnsupportedMedia):
        scrub(b"\xff\xd8\xff\xe0" + b"\x00" * 10)


def test_jpeg_comment_xmp_iptc_not_rewritten():
    buf = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "JPEG", comment=b"FictionalSecret")
    assert b"FictionalSecret" in buf.getvalue()
    out, _ = scrub(buf.getvalue())
    assert b"FictionalSecret" not in out
    assert "comment" not in Image.open(BytesIO(out)).info


def test_jpeg_xmp_and_iptc_removed():
    buf = BytesIO()
    Image.new("RGB", (8, 8), "red").save(
        buf, "JPEG", xmp=b"<x:xmpmeta>FictionalXmp</x:xmpmeta>"
    )
    raw = buf.getvalue()
    iptc = b"Photoshop 3.0\x008BIMFictionalIptc"
    raw = raw[:2] + b"\xff\xed" + (len(iptc) + 2).to_bytes(2, "big") + iptc + raw[2:]
    assert b"FictionalIptc" in raw
    out, _ = scrub(raw)
    assert b"FictionalXmp" not in out and b"FictionalIptc" not in out


def test_png_palette_transparency_kept():
    buf = BytesIO()
    Image.new("P", (4, 4), 0).save(buf, "PNG", transparency=0)
    out, _ = scrub(buf.getvalue())
    assert "transparency" in Image.open(BytesIO(out)).info


def test_pdf_file_attachment_annotation_removed():
    w = PdfWriter()
    page = w.add_blank_page(100, 100)
    ef = w._add_object(DictionaryObject({NameObject("/Type"): NameObject("/EmbeddedFile")}))
    fs = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Filespec"),
            NameObject("/EF"): DictionaryObject({NameObject("/F"): ef}),
        }
    )
    annot = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/FileAttachment"),
            NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (0, 0, 10, 10)]),
            NameObject("/FS"): w._add_object(fs),
        }
    )
    page[NameObject("/Annots")] = ArrayObject([w._add_object(annot)])
    buf = BytesIO()
    w.write(buf)
    assert b"/EmbeddedFile" in buf.getvalue()
    out, _ = scrub(buf.getvalue())
    assert b"/EmbeddedFile" not in out and b"/FileAttachment" not in out


def test_pdf_page_and_xobject_xmp_removed():
    w = PdfWriter()
    page = w.add_blank_page(100, 100)

    def xmp():
        s = StreamObject()
        s.set_data(b"<x:xmpmeta>FictionalXmp</x:xmpmeta>")
        return w._add_object(s)

    img = StreamObject()
    img.set_data(b"\x00")
    img[NameObject("/Subtype")] = NameObject("/Image")
    img[NameObject("/Metadata")] = xmp()
    inner = StreamObject()
    inner.set_data(b"")
    inner[NameObject("/Subtype")] = NameObject("/Form")
    inner[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im"): w._add_object(img)})}
    )
    form = StreamObject()
    form.set_data(b"")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/Metadata")] = xmp()
    form[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/In"): w._add_object(inner)})}
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): w._add_object(form)})}
    )
    page[NameObject("/Metadata")] = xmp()
    buf = BytesIO()
    w.write(buf)
    assert b"FictionalXmp" in buf.getvalue()
    out, _ = scrub(buf.getvalue())
    assert b"FictionalXmp" not in out
