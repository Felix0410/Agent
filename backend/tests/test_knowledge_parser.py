"""用合成的两页 PDF 验证真实 Docling 来源位置。"""

import pytest

from minideerflow.knowledge.models import KnowledgeError
from minideerflow.knowledge.parser import parse_document


def sample_pdf(*lines: str) -> bytes:
    """生成最小文本层 PDF，空行可模拟无文字层页面。"""
    page_ids = range(3, 3 + len(lines))
    font_id = 3 + len(lines)
    kids = " ".join(f"{page} 0 R" for page in page_ids)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(lines)} >>".encode(),
    ]
    for index in range(len(lines)):
        stream_id = font_id + 1 + index
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {stream_id} 0 R >>".encode()
        )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for line in lines:
        body = f"BT /F1 16 Tf 55 700 Td ({line}) Tj ET".encode()
        objects.append(f"<< /Length {len(body)} >>\nstream\n".encode() + body + b"\nendstream")
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\x00\n")
    offsets = [0]
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(data)


def test_pdf_real_provenance():
    lines = ("First page contains a violet compass.", "Second page contains a copper lantern.")
    parsed = parse_document("application/pdf", sample_pdf(*lines))
    assert [(b.text, b.page_numbers) for b in parsed.blocks] == list(zip(lines, [(1,), (2,)]))
    assert len({b.source_ref for b in parsed.blocks}) == 2


@pytest.mark.parametrize(
    "mime,data,limit,code",
    [
        ("text/plain", b"\xff", 100, "INVALID_FILE_CONTENT"),
        ("text/plain", b"\n", 100, "NO_DOCUMENT_TEXT"),
        ("application/pdf", b"bad", 100, "INVALID_PDF"),
        ("application/pdf", sample_pdf(""), 100, "NO_DOCUMENT_TEXT"),
        ("application/pdf", sample_pdf("A", "B"), 1, "DOCUMENT_PAGE_LIMIT"),
    ],
)
def test_parse_failures(mime, data, limit, code):
    with pytest.raises(KnowledgeError, match=".+") as exc:
        parse_document(mime, data, limit)
    assert exc.value.code == code


def test_text_source():
    text = "# 中文\r\n第一行\r\n\r\n## English\r\nFirst line\r\n"
    parsed = parse_document("text/markdown", text.encode())
    assert "".join(b.text for b in parsed.blocks) == text
    assert [(b.section, b.first_line, b.page_numbers) for b in parsed.blocks] == [
        ("中文", 1, None),
        ("English", 4, None),
    ]
    assert parse_document("text/plain", b"# title").blocks[0].section is None


def test_markdown_section_labels_preserve_literal_hash_and_bound_metadata():
    text = "# C#\n\n## " + "长" * 450 + " ###\nsource\n"
    parsed = parse_document("text/markdown", text.encode())
    assert parsed.blocks[0].section == "C#"
    assert parsed.blocks[1].section == "长" * 200 + "…"
    assert "".join(block.text for block in parsed.blocks) == text
