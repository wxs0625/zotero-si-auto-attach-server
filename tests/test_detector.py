from app.detector import (
    detect_binary_kind,
    detect_publisher,
    infer_ext_from_url,
    is_excluded_non_si,
    normalize_doi,
)


def test_normalize_doi():
    assert normalize_doi("https://doi.org/10.1002/adfm.79063") == "10.1002/adfm.79063"
    assert normalize_doi("doi: 10.1021/jacs.1c00001") == "10.1021/jacs.1c00001"
    assert normalize_doi("10.1038/s41586-024-00001-1") == "10.1038/s41586-024-00001-1"


def test_detect_publisher():
    assert detect_publisher("https://onlinelibrary.wiley.com/doi/abs/10.1002/adfm.79063", "") == "wiley"
    assert detect_publisher("", "10.1021/jacs.3c00001") == "acs"
    assert detect_publisher("https://pubs.rsc.org/en/content/articlelanding/2024/ee/d4ee00001a", "") == "rsc"
    assert detect_publisher("https://www.nature.com/articles/s41586-024-07123-4", "") == "nature"
    assert detect_publisher("https://link.springer.com/article/10.1007/s00000-024-00001-0", "") == "springer"
    assert detect_publisher("https://www.sciencedirect.com/science/article/pii/S2542435124000011", "") == "elsevier"
    assert detect_publisher("https://www.cell.com/joule/fulltext/S2542-4351(24)00001-1", "") == "cell"
    assert detect_publisher("https://www.science.org/doi/10.1126/science.abc1234", "") == "science"
    assert detect_publisher("https://onlinelibrary.wiley.com/doi/10.1002/x", "", explicit="wiley") == "wiley"


def test_detect_binary_kind():
    pdf_bytes = b"%PDF-1.7\n" + b"0" * 600
    assert detect_binary_kind(pdf_bytes) == "pdf"

    docx_bytes = b"PK\x03\x04" + b"word/document.xml" + b"0" * 600
    assert detect_binary_kind(docx_bytes, ext_hint="docx") == "docx"

    doc_bytes = b"\xd0\xcf\x11\xe0" + b"0" * 600
    assert detect_binary_kind(doc_bytes) == "doc"

    html_bytes = b"<!DOCTYPE html><html><body>Login</body></html>" + b" " * 600
    assert detect_binary_kind(html_bytes, ext_hint="pdf", content_type="text/html") is None

    tiny_pdf = b"%PDF-1.4\n123"
    assert detect_binary_kind(tiny_pdf) is None


def test_is_excluded_non_si():
    assert is_excluded_non_si("Transparent Peer Review File.pdf") is True
    assert is_excluded_non_si("Reporting Summary") is True
    assert is_excluded_non_si("Combined PDF of the Main Article and Supplementary") is True
    assert is_excluded_non_si("movie_s1.mp4") is True
    assert is_excluded_non_si("Supporting Information PDF") is False


def test_infer_ext_from_url():
    assert infer_ext_from_url("https://onlinelibrary.wiley.com/action/downloadSupplement?doi=10.1002%2Fx&file=si.pdf") == "pdf"
    assert infer_ext_from_url("https://onlinelibrary.wiley.com/action/downloadSupplement?doi=10.1002%2Fx&file=si.docx") == "docx"
    assert infer_ext_from_url("https://pubs.rsc.org/en/content/article-supplement/12345/pdf/si") == "pdf"
