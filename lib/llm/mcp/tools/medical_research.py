"""
Medical research tools for the local MCP server.

Wraps the NCBI (PubMed), Medline (MedlinePlus Connect), and ClinicalTrials.gov
API services from arsmedicatech-nanoservices. No code is duplicated — the
underlying service classes are imported directly from amt_nano.

Env vars expected in .env (same file the MCP server already loads):
    NCBI_API_KEY   — NCBI Entrez API key (free at https://www.ncbi.nlm.nih.gov/account/)
    NCBI_EMAIL     — contact email sent with every Entrez request (ToS requirement)
"""

import json
import os
import sys
from typing import Any, Dict, List

from amt_nano.services.apis import NCBI, ClinicalTrials, ICD10Code, Medline  # noqa: E402
from amt_nano.logger import Logger  # noqa: E402
from amt_nano.services.encryption import get_encryption_service
from fastmcp.server.dependencies import get_http_request
from starlette.requests import Request

from .mcp_optimal_tools import mcp  # type: ignore  # noqa: E402

# ── Singletons ────────────────────────────────────────────────────────────────
_logger = Logger(name="medical_research")
_medline = Medline(logger=_logger)
_clinical_trials = ClinicalTrials(logger=_logger)


# ── Helpers ───────────────────────────────────────────────────────────────────
def _get_ncbi(req: Request) -> NCBI:
    """Instantiate NCBI client from per-request encrypted headers."""
    enc = get_encryption_service()

    enc_api_key = req.headers.get("x-ncbi-api-key", "")
    enc_email = req.headers.get("x-ncbi-email", "")

    api_key = enc.decrypt_api_key(enc_api_key) if enc_api_key else os.getenv("NCBI_API_KEY", "")
    email = enc.decrypt_api_key(enc_email) if enc_email else os.getenv("NCBI_EMAIL", "")

    return NCBI(email=email, logger=_logger, api_key=api_key)

def _format_pubmed_results(hits: List[Dict[str, Any]], total: int) -> str:
    """Render PubMed hits as a readable string for the LLM / user."""
    if not hits:
        return "No results found."
    lines = [f"Total matching articles in PubMed: {total:,}\n"]
    for i, art in enumerate(hits, 1):
        lines.append(f"{i}. {art['title']}")
        lines.append(f"   Journal : {art['journal']}  ({art['pubdate']})")
        lines.append(f"   Authors : {art['authors']}")
        lines.append(f"   PMID    : {art['pmid']}")
        if art.get("abstract"):
            snippet = art["abstract"][:400].replace("\n", " ")
            lines.append(f"   Abstract: {snippet}...")
        lines.append("")
    return "\n".join(lines)


# ── Tool functions ────────────────────────────────────────────────────────────
@mcp.tool
def search_pubmed(query: str, max_results: int = 10, with_abstracts: bool = True) -> str:
    """
    Search PubMed for peer-reviewed medical literature.

    Uses NCBI's Entrez E-utilities (esearch + esummary + efetch) to find
    articles matching the query. Returns titles, journals, authors, PMIDs,
    and optionally truncated abstracts.

    Args:
        query:         Free-text or boolean PubMed query
                       (e.g. "asthma[MeSH] AND etiology[subheading]").
        max_results:   Maximum number of articles to return (default 10).
        with_abstracts: If True, fetches the abstract for each article
                        (slower but more informative).
    """
    req: Request = get_http_request()
    ncbi = _get_ncbi(req)
    try:
        hits, total = ncbi.search_pubmed(
            query, max_records=max_results, with_abstract=with_abstracts
        )
        return _format_pubmed_results(hits, total)
    except Exception as exc:
        return f"PubMed search failed: {exc}"

@mcp.tool
def fetch_medline_by_icd10(icd10_code: str) -> str:
    """
    Fetch patient-friendly medical information from MedlinePlus Connect
    for a given ICD-10-CM code.

    MedlinePlus Connect returns structured health topic data including
    condition summaries, related links, and NIH resources.

    Args:
        icd10_code: A valid ICD-10-CM code (e.g. "J45.40" for asthma, "E11.9" for type-2 diabetes).
    """
    try:
        code = ICD10Code(icd10_code.strip())
        result = _medline.fetch_medline(code)
        if "error" in result:
            return f"Medline error: {result['error']}"
        return json.dumps(result, indent=2)
    except Exception as exc:
        return f"Medline fetch failed: {exc}"

@mcp.tool
def search_clinical_trials(query: str) -> str:
    """
    Search ClinicalTrials.gov for studies matching a condition or treatment.

    Queries the ClinicalTrials.gov v2 API and returns study titles,
    phases, statuses, and brief descriptions for matching trials.

    Args:
        query: Condition or intervention to search for
               (e.g. "asthma", "type 2 diabetes", "metformin", "COVID-19 vaccine").
    """
    try:
        result = _clinical_trials.fetch_clinical_trials(query)
        if "error" in result:
            return f"ClinicalTrials error: {result['error']}"

        studies = result.get("studies", [])
        if not studies:
            return "No clinical trials found for that query."

        total = result.get("totalCount", len(studies))
        lines = [f"Total matching trials: {total}\n"]
        for i, study in enumerate(studies[:10], 1):
            proto = study.get("protocolSection", {})
            id_mod = proto.get("identificationModule", {})
            status_mod = proto.get("statusModule", {})
            desc_mod = proto.get("descriptionModule", {})

            lines.append(f"{i}. {id_mod.get('briefTitle', 'N/A')}")
            lines.append(f"   NCT ID  : {id_mod.get('nctId', 'N/A')}")
            lines.append(f"   Status  : {status_mod.get('overallStatus', 'N/A')}")
            brief = desc_mod.get("briefSummary", "")[:300].replace("\n", " ")
            if brief:
                lines.append(f"   Summary : {brief}...")
            lines.append("")
        return "\n".join(lines)
    except Exception as exc:
        return f"ClinicalTrials search failed: {exc}"
