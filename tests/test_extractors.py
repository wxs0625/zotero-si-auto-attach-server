from app.extractors import run_extractors
from app.extractors.elsevier import extract_pii
from app.extractors.nature_springer import build_nature_cdn_url
from app.extractors.wiley import extract_wiley_suppl_endpoint


def test_wiley_extractor_and_suppl_endpoint():
    html = """
    <html>
      <head><meta name="citation_pdf_url" content="https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/adfm.79063"/></head>
      <body>
        <div data-suppl="/action/showSupplements?doi=10.1002%2Fadfm.79063"></div>
        <section class="article-section__supporting">
          <a href="/action/downloadSupplement?doi=10.1002%2Fadfm.79063&file=adfm79063-sup-0001-SuppMat.docx">Supporting Information</a>
        </section>
      </body>
    </html>
    """
    res = run_extractors(
        "wiley",
        url="https://onlinelibrary.wiley.com/doi/abs/10.1002/adfm.79063",
        doi="10.1002/adfm.79063",
        html=html,
    )
    assert "https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/adfm.79063" in res.full_text_urls
    assert len(res.si_candidates) == 1
    assert res.si_candidates[0].ext == "docx"
    assert "downloadSupplement" in res.si_candidates[0].url
    assert extract_wiley_suppl_endpoint(html, "https://onlinelibrary.wiley.com/doi/abs/10.1002/adfm.79063") == (
        "https://onlinelibrary.wiley.com/action/showSupplements"
    )


def test_acs_extractor():
    html = """
    <html>
      <head><meta name="citation_pdf_url" content="https://pubs.acs.org/doi/pdf/10.1021/jacs.4c00001"/></head>
      <body>
        <div class="supInfoBox">
          <a href="/doi/suppl/10.1021/jacs.4c00001/suppl_file/ja4c00001_si_001.pdf">Supporting Information (PDF)</a>
          <a href="/doi/suppl/10.1021/jacs.4c00001/suppl_file/ja4c00001_si_002.cif">Crystallographic Data (CIF)</a>
        </div>
      </body>
    </html>
    """
    res = run_extractors(
        "acs",
        url="https://pubs.acs.org/doi/10.1021/jacs.4c00001",
        doi="10.1021/jacs.4c00001",
        html=html,
    )
    assert "https://pubs.acs.org/doi/pdf/10.1021/jacs.4c00001" in res.full_text_urls
    assert len(res.si_candidates) == 1
    assert res.si_candidates[0].url.endswith("ja4c00001_si_001.pdf")


def test_rsc_extractor():
    html = """
    <html>
      <head><meta name="citation_pdf_url" content="https://pubs.rsc.org/en/content/articlepdf/2024/ee/d4ee00001a"/></head>
      <body>
        <div class="dataSuppLink">
          <a href="/en/content/article-supplement/998877/pdf/supporting-information">Supplementary information</a>
        </div>
      </body>
    </html>
    """
    res = run_extractors(
        "rsc",
        url="https://pubs.rsc.org/en/content/articlelanding/2024/ee/d4ee00001a",
        doi="10.1039/d4ee00001a",
        html=html,
    )
    assert len(res.full_text_urls) >= 1
    assert len(res.si_candidates) == 1
    assert "/article-supplement/998877/pdf/" in res.si_candidates[0].url


def test_nature_extractor_filters_peer_review_and_builds_cdn():
    html = """
    <html>
      <head><meta name="citation_pdf_url" content="https://www.nature.com/articles/s41586-024-07123-4.pdf"/></head>
      <body>
        <section id="supplementary-information">
          <a data-test="supp-info-link" href="https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/MediaObjects/41586_2024_7123_MOESM2_ESM.pdf">Peer Review File</a>
          <a data-test="supp-info-link" href="https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/MediaObjects/41586_2024_7123_MOESM1_ESM.pdf">Supplementary Information</a>
        </section>
      </body>
    </html>
    """
    res = run_extractors(
        "nature",
        url="https://www.nature.com/articles/s41586-024-07123-4",
        doi="10.1038/s41586-024-07123-4",
        html=html,
    )
    assert "https://www.nature.com/articles/s41586-024-07123-4.pdf" in res.full_text_urls
    assert res.si_candidates[0].url.endswith("MOESM1_ESM.pdf")
    assert all("MOESM2_ESM" not in c.url for c in res.si_candidates)
    assert build_nature_cdn_url("10.1038/s41586-024-07123-4") == (
        "https://static-content.springer.com/esm/art%3A10.1038%2Fs41586-024-07123-4/"
        "MediaObjects/41586_2024_7123_MOESM1_ESM.pdf"
    )


def test_elsevier_cell_pii_and_si():
    url = "https://www.cell.com/joule/fulltext/S2542-4351(24)00001-1"
    assert extract_pii(url=url) == "S2542435124000011"
    html = """
    <html>
      <body>
        <div class="supplemental-information">
          <a href="https://ars.els-cdn.com/content/image/1-s2.0-S2542435124000011-mmc1.pdf">Document S1. Supplemental Information</a>
          <a href="https://ars.els-cdn.com/content/image/1-s2.0-S2542435124000011-mmc2.pdf">Combined PDF of the main article and supplementary</a>
        </div>
      </body>
    </html>
    """
    res = run_extractors("cell", url=url, doi="10.1016/j.joule.2024.01.001", html=html)
    assert any("showPdf?pii=S2542435124000011" in u for u in res.full_text_urls)
    assert res.si_candidates[0].url.endswith("1-s2.0-S2542435124000011-mmc1.pdf")
    assert all("mmc2.pdf" not in c.url for c in res.si_candidates if c.source == "html")
