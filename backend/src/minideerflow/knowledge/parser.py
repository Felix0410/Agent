"""从 Workspace 已校验字节提取来源，不接受 URL 或文件路径。"""

import re
from functools import lru_cache
from importlib.metadata import version
from io import BytesIO

from minideerflow.knowledge.models import KnowledgeError, ParsedDocument, SourceBlock

_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)\s*$")
_HEADING_END = re.compile(r"(?:^|[ \t])#+[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _section_label(title: str) -> str | None:
    # 来源标签随切片持久化，极长标题的完整内容仍在原文内可查。
    title = title.strip()
    return (title[:200] + "…" if len(title) > 200 else title) or None


def _parse_text(mime: str, data: bytes) -> ParsedDocument:
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeError:
        raise KnowledgeError("INVALID_FILE_CONTENT", "Text must use valid UTF-8", 422) from None

    # 以空行或标题划界，保留每一行的原文和全文件字符偏移。
    blocks = []
    paragraph: list[str] = []
    section = None
    fence = ""
    start_offset = offset = 0
    start_line = 1
    for line_no, line in enumerate(text.splitlines(keepends=True), 1):
        marker = _FENCE.match(line) if mime == "text/markdown" else None
        heading = _HEADING.match(line) if mime == "text/markdown" and not fence else None
        if heading and paragraph:
            blocks.append(
                SourceBlock("".join(paragraph), "text", section, None, start_offset, start_line)
            )
            paragraph.clear()
        if not fence and not line.strip() and paragraph and any(part.strip() for part in paragraph):
            paragraph.append(line)
            blocks.append(
                SourceBlock("".join(paragraph), "text", section, None, start_offset, start_line)
            )
            paragraph.clear()
            offset += len(line)
            continue
        if heading:
            section = _section_label(_HEADING_END.sub("", heading[1]))
        if marker:
            delimiter, rest = marker.groups()
            if not fence:
                fence = delimiter
            elif delimiter[0] == fence[0] and len(delimiter) >= len(fence) and not rest.strip():
                fence = ""
        if not paragraph:
            start_offset, start_line = offset, line_no
        paragraph.append(line)
        offset += len(line)
    if paragraph:
        blocks.append(
            SourceBlock("".join(paragraph), "text", section, None, start_offset, start_line)
        )
    return ParsedDocument(tuple(blocks), "utf8-v2")


@lru_cache(maxsize=1)
def _converter():
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline

    options = PdfPipelineOptions(
        do_ocr=False,
        do_table_structure=False,
        generate_page_images=False,
        generate_picture_images=False,
        enable_remote_services=False,
        allow_external_plugins=False,
        document_timeout=90,
    )
    converter = DocumentConverter(
        allowed_formats=[InputFormat.PDF],
        format_options={
            InputFormat.PDF: PdfFormatOption(
                pipeline_cls=StandardPdfPipeline, pipeline_options=options
            )
        },
    )
    converter.initialize_pipeline(InputFormat.PDF)
    return converter


def _parse_pdf(data: bytes, max_pages: int) -> ParsedDocument:
    # 1. 先检查物理页数，超限不让 Docling 处理截取后的子集。
    try:
        from docling.datamodel.base_models import ConversionStatus, DocumentStream
        from docling_core.types.doc import SectionHeaderItem, TextItem, TitleItem
        from pypdfium2 import PdfDocument

        with PdfDocument(data) as pdf:
            page_count = len(pdf)
    except ImportError:
        raise KnowledgeError("PARSER_UNAVAILABLE", "PDF parser is unavailable", 503) from None
    except Exception:  # noqa: BLE001 - 第三方异常可能含路径或原文，统一脱敏。
        raise KnowledgeError("INVALID_PDF", "PDF could not be opened", 422) from None
    if page_count > max_pages:
        raise KnowledgeError("DOCUMENT_PAGE_LIMIT", "PDF page limit exceeded", 413)

    # 2. 模型资源初始化失败有独立状态，实际转换严格要求完整成功。
    try:
        converter = _converter()
    except Exception:  # noqa: BLE001 - 第三方异常可能含路径或原文，统一脱敏。
        raise KnowledgeError(
            "PARSER_UNAVAILABLE", "PDF parser resources are unavailable", 503
        ) from None
    try:
        result = converter.convert(
            DocumentStream(name="input.pdf", stream=BytesIO(data)),
            max_num_pages=max_pages,
            raises_on_error=False,
        )
    except Exception:  # noqa: BLE001 - 第三方异常可能含路径或原文，统一脱敏。
        raise KnowledgeError("PDF_CONVERSION_FAILED", "PDF conversion failed", 422) from None
    if result.status != ConversionStatus.SUCCESS:
        raise KnowledgeError("PDF_CONVERSION_FAILED", "PDF conversion was incomplete", 422)

    # 3. provenance 给的是物理页。缺失或异常时留空，保留结构元素自身的引用。
    blocks = []
    section = None
    for item, _ in result.document.iterate_items():
        if not isinstance(item, TextItem) or not item.text.strip():
            continue
        if isinstance(item, (TitleItem, SectionHeaderItem)):
            section = _section_label(item.text)
        pages = tuple(
            sorted({prov.page_no for prov in item.prov if 1 <= prov.page_no <= page_count})
        )
        blocks.append(SourceBlock(item.text, item.self_ref, section, pages or None))
    return ParsedDocument(tuple(blocks), f"docling-{version('docling')}")


def parse_document(mime: str, data: bytes, max_pages: int = 100) -> ParsedDocument:
    """解析支持的文档类型，要求至少一个可定位的文本块。"""
    if mime == "application/pdf":
        parsed = _parse_pdf(data, max_pages)
    elif mime in {"text/plain", "text/markdown"}:
        parsed = _parse_text(mime, data)
    else:
        raise KnowledgeError("UNSUPPORTED_FILE_TYPE", "Unsupported document type", 422)
    if not any(block.text.strip() for block in parsed.blocks):
        raise KnowledgeError("NO_DOCUMENT_TEXT", "Document contains no usable text", 422)
    return parsed
