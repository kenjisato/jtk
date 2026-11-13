from io import BytesIO

import pytest
from PIL import Image, PngImagePlugin
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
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
    assert "password" in e.value.kind


def test_heic_and_garbage_rejected():
    for data in (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 32, b"not an image"):
        with pytest.raises(UnsupportedMedia) as e:
            scrub(data)
        assert str(e.value) == f"Unsupported file ({e.value.kind})"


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


def _segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + (len(payload) + 2).to_bytes(2, "big") + payload


def _pdf_with_jpeg(jpeg: bytes, mode: str = "RGB", size: tuple[int, int] | None = None) -> bytes:
    w = PdfWriter()
    page = w.add_blank_page(100, 100)
    width, height = size or Image.open(BytesIO(jpeg)).size
    xo = StreamObject()
    xo.set_data(jpeg)
    xo.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(width),
            NameObject("/Height"): NumberObject(height),
            NameObject("/ColorSpace"): NameObject(
                "/DeviceCMYK" if mode == "CMYK" else "/DeviceRGB"
            ),
            NameObject("/BitsPerComponent"): NumberObject(8),
            NameObject("/Filter"): NameObject("/DCTDecode"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im"): w._add_object(xo)})}
    )
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def _image_stream(pdf: bytes) -> bytes:
    page = PdfReader(BytesIO(pdf)).pages[0]
    return page["/Resources"]["/XObject"]["/Im"].get_object()._data


def test_pdf_embedded_jpeg_exif_removed():
    from PIL import ImageCms

    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    exif = Image.Exif()
    exif[0x013B] = "FictionalArtist"  # Artist
    exif[0x8825] = {1: "N", 2: (35.0, 0.0, 0.0), 0x1B: "FictionalGpsArea"}  # GPS
    buf = BytesIO()
    Image.new("RGB", (12, 8), "red").save(
        buf, "JPEG", exif=exif, icc_profile=icc, comment=b"FictionalComment",
        xmp=b"<x:xmpmeta>FictionalXmp</x:xmpmeta>",
    )
    raw = buf.getvalue()
    raw = raw[:2] + _segment(0xED, b"Photoshop 3.0\x008BIMFictionalIptc") + raw[2:]
    src = _pdf_with_jpeg(raw)
    secrets = (b"FictionalArtist", b"FictionalGpsArea", b"FictionalComment",
               b"FictionalXmp", b"FictionalIptc")
    assert all(s in src for s in secrets)
    out, _ = scrub(src)
    for s in secrets:
        assert s not in out, s
    img = Image.open(BytesIO(_image_stream(out)))
    img.load()
    assert img.size == (12, 8)
    assert not img.getexif()
    assert img.info.get("icc_profile") == icc


def test_pdf_stamp_appearance_jpeg_exif_removed():
    exif = Image.Exif()
    exif[0x013B] = "FictionalStampArtist"  # Artist
    buf = BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, "JPEG", exif=exif)
    r = PdfReader(BytesIO(_pdf_with_jpeg(buf.getvalue())))
    w = PdfWriter()
    page = w.add_page(r.pages[0])
    image = page["/Resources"]["/XObject"].raw_get("/Im")
    del page[NameObject("/Resources")]
    ap = StreamObject()
    ap.set_data(b"q 4 0 0 4 0 0 cm /Im Do Q")
    ap[NameObject("/Subtype")] = NameObject("/Form")
    ap[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Im"): image})}
    )
    stamp = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Stamp"),
            NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (0, 0, 10, 10)]),
            NameObject("/AP"): DictionaryObject({NameObject("/N"): w._add_object(ap)}),
        }
    )
    page[NameObject("/Annots")] = ArrayObject([w._add_object(stamp)])
    out_buf = BytesIO()
    w.write(out_buf)
    assert b"FictionalStampArtist" in out_buf.getvalue()
    out, _ = scrub(out_buf.getvalue())
    assert b"FictionalStampArtist" not in out


def test_pdf_embedded_cmyk_jpeg_keeps_adobe_marker():
    buf = BytesIO()
    Image.new("CMYK", (4, 4), (0, 0, 0, 0)).save(buf, "JPEG")
    out, _ = scrub(_pdf_with_jpeg(buf.getvalue(), mode="CMYK"))
    img = Image.open(BytesIO(_image_stream(out)))
    img.load()
    assert img.mode == "CMYK" and "adobe" in img.info


def test_pdf_embedded_malformed_jpeg_rejected():
    buf = BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, "JPEG")
    raw = buf.getvalue()
    broken = raw[:2] + b"\xff\xe1\xff\xff" + b"short"  # 長さが中身を超える APP1
    with pytest.raises(UnsupportedMedia) as e:
        scrub(_pdf_with_jpeg(broken, size=(4, 4)))
    assert e.value.kind == "PDF that cannot be opened"


def _text_annot(w, title: str, **extra) -> DictionaryObject:
    annot = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Annot"),
            NameObject("/Subtype"): NameObject("/Text"),
            NameObject("/Rect"): ArrayObject([FloatObject(v) for v in (0, 0, 10, 10)]),
            NameObject("/T"): TextStringObject(title),
            NameObject("/Contents"): TextStringObject("FictionalNote"),
        }
    )
    for k, v in extra.items():
        annot[NameObject("/" + k)] = TextStringObject(v)
    return annot


def test_pdf_annotation_authors_and_piece_info_removed():
    w = PdfWriter()
    page = w.add_blank_page(100, 100)
    popup = _text_annot(w, "FictionalPopupAuthor")
    popup[NameObject("/Subtype")] = NameObject("/Popup")
    popup_ref = w._add_object(popup)
    note = _text_annot(
        w, "架空 花子", RC="<p>FictionalRich</p>", NM="FictionalNm", M="D:20261001",
        CreationDate="D:20261001", Subj="FictionalSubj",
    )
    note[NameObject("/Popup")] = popup_ref
    widget = _text_annot(w, "FictionalField", TU="FictionalTooltip", TM="FictionalMapping")
    widget[NameObject("/Subtype")] = NameObject("/Widget")
    page[NameObject("/Annots")] = ArrayObject(
        [w._add_object(note), popup_ref, w._add_object(widget)]
    )
    piece = DictionaryObject(
        {NameObject("/App"): DictionaryObject(
            {NameObject("/Private"): TextStringObject("FictionalPiece")}
        )}
    )
    page[NameObject("/PieceInfo")] = piece
    page[NameObject("/LastModified")] = TextStringObject("D:20261001")
    form = StreamObject()
    form.set_data(b"")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/PieceInfo")] = DictionaryObject(
        {NameObject("/App"): TextStringObject("FictionalFormPiece")}
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): w._add_object(form)})}
    )
    buf = BytesIO()
    w.write(buf)
    src = buf.getvalue()
    secrets = (b"FictionalPopupAuthor", b"FictionalRich", b"FictionalNm", b"FictionalSubj",
               b"FictionalField", b"FictionalTooltip", b"FictionalMapping",
               b"FictionalPiece", b"FictionalFormPiece")
    assert all(s in src for s in secrets)
    out, _ = scrub(src)
    for s in secrets:
        assert s not in out, s
    p = PdfReader(BytesIO(out)).pages[0]
    for ref in p["/Annots"]:
        annot = ref.get_object()
        for key in ("/T", "/RC", "/NM", "/M", "/CreationDate", "/Subj", "/TU", "/TM"):
            assert key not in annot, key
        assert annot["/Contents"] == "FictionalNote"
    assert "/PieceInfo" not in p and "/LastModified" not in p


def test_pdf_warnings_do_not_reach_stderr(caplog, capsys):
    import logging
    import re

    w = PdfWriter()
    w.add_blank_page(72, 72)
    buf = BytesIO()
    w.write(buf)
    broken = re.sub(
        rb"startxref\s+(\d+)",
        lambda m: b"startxref\n" + str(int(m.group(1)) + 3).encode(),
        buf.getvalue(),
    )
    level = logging.getLogger("pypdf").level
    with caplog.at_level(logging.DEBUG):
        scrub(broken)
    assert not [r for r in caplog.records if r.name.startswith("pypdf")]
    assert capsys.readouterr().err == ""
    assert logging.getLogger("pypdf").level == level


def test_decompression_bomb_reported_as_too_large(monkeypatch):
    buf = BytesIO()
    Image.new("RGB", (20, 20), "red").save(buf, "PNG")
    for limit in (300, 100):  # 300 は警告（400 > 300）、100 は例外（400 > 2 * 100）
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", limit)
        with pytest.raises(UnsupportedMedia) as e:
            scrub(buf.getvalue())
        assert e.value.kind == "image too large", limit


def _exif_jpeg(artist: str, size=(8, 8), **kw) -> bytes:
    exif = Image.Exif()
    exif[0x013B] = artist
    buf = BytesIO()
    Image.new("RGB", size, "red").save(buf, "JPEG", exif=exif, **kw)
    return buf.getvalue()


def _scrubbed_image(src: bytes) -> bytes:
    out, _ = scrub(src)
    return out


def test_pdf_embedded_mpo_secondary_frame_exif_removed():
    exif = Image.Exif()
    exif[0x013B] = "FictionalArtist"
    buf = BytesIO()
    Image.new("RGB", (8, 8), "red").save(
        buf, "MPO", save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")], exif=exif
    )
    raw = buf.getvalue()
    assert raw.count(b"FictionalArtist") >= 2  # 主画像の後ろの枠にも入っている
    out = _scrubbed_image(_pdf_with_jpeg(raw))
    assert b"FictionalArtist" not in out
    img = Image.open(BytesIO(_image_stream(out)))
    img.load()
    assert img.size == (8, 8)


def test_pdf_embedded_jpeg_trailing_data_after_eoi_removed():
    raw = _exif_jpeg("FictionalTrailer")
    primary = _exif_jpeg("FictionalArtistOk")
    primary = primary[:2] + primary[primary.index(b"\xff\xdb"):]  # APP1 を除いた主画像
    src = _pdf_with_jpeg(primary + raw)
    assert b"FictionalTrailer" in src
    out = _scrubbed_image(src)
    assert b"FictionalTrailer" not in out
    data = _image_stream(out)
    assert data.endswith(b"\xff\xd9")
    Image.open(BytesIO(data)).load()


def test_pdf_embedded_progressive_jpeg_comment_between_scans_removed():
    buf = BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, "JPEG", progressive=True)
    raw = buf.getvalue()
    first = raw.index(b"\xff\xda")
    second = raw.index(b"\xff\xda", first + 2)
    raw = raw[:second] + _segment(0xFE, b"FictionalScanComment") + raw[second:]
    out = _scrubbed_image(_pdf_with_jpeg(raw))
    assert b"FictionalScanComment" not in out
    img = Image.open(BytesIO(_image_stream(out)))
    img.load()
    assert img.size == (16, 16)


def test_pdf_embedded_jpeg_without_eoi_rejected():
    buf = BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "JPEG")
    raw = buf.getvalue()
    assert raw.endswith(b"\xff\xd9")
    with pytest.raises(UnsupportedMedia) as e:
        scrub(_pdf_with_jpeg(raw[:-2], size=(8, 8)))
    assert e.value.kind == "PDF that cannot be opened"
