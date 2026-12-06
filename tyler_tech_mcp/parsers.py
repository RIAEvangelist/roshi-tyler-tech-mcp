"""Pure parsers for live Tyler Technologies Odyssey File & Serve (OfsEfsp) JSON payloads.

Matches the verified REST/BFF schemas observed on `https://<portal>.tylertech.cloud/OfsEfsp/api/*`:
  - `POST /api/filinghistory/filing/history`
  - `POST /api/filinghistory/filing/drafts`
  - `POST /api/envelope/details` + `GET /api/parties/all/get/{envelopeGuid}`
  - `POST /api/serviceContact/firm-public/get/`
  - `GET  /api/paymentaccount/all`
  - `POST /api/template/filter/get/`
  - `POST /api/bookmark/filter/get/`
  - `GET  /api/config/location/extendedconfig/{loc}` + `GET /api/envelope/getLocationPolicy/{loc}`
  - `POST /api/case/search`
"""

from __future__ import annotations

import re
from typing import Any

from .config import DEFAULT_MAX_ATTACHMENT_BYTES, DEFAULT_MAX_ENVELOPE_BYTES, URGENT_STATUSES

_STATUS_PRIORITY: dict[str, int] = {
    "Rejected": 100,
    "Returned For Correction": 95,
    "Returned To Filer": 92,
    "Submission Failed": 90,
    "EFM Exception": 88,
    "Unexpected Error": 86,
    "Denied": 85,
    "Error": 84,
    "Under Review": 70,
    "Submitting": 68,
    "Submitted": 65,
    "Submitted Service": 62,
    "Reviewed": 55,
    "Accepted": 50,
    "Manually Accepted": 49,
    "Receipted": 48,
    "Granted": 47,
    "Served": 45,
    "Deferred": 42,
    "Moot": 40,
    "Cancelled": 30,
    "Other": 20,
    "Draft": 10,
    "Unknown": 5,
}

# Verified from live Tyler OfsEfsp frontend FilingStatus enum (-1..22)
_INT_STATUS_MAP: dict[int, str] = {
    -1: "Unknown",
    0: "Draft",
    1: "Submitted",
    2: "Accepted",
    3: "Rejected",
    4: "Submission Failed",
    5: "Manually Accepted",
    6: "Cancelled",
    7: "Deferred",
    8: "EFM Exception",
    9: "Unexpected Error",
    10: "Submitting",
    11: "Reviewed",
    12: "Served",
    13: "Under Review",
    14: "Receipted",
    15: "Granted",
    16: "Moot",
    17: "Denied",
    18: "Returned To Filer",
    19: "Error",
    20: "Other",
    21: "Submitted Service",
    22: "Returned For Correction",
}

_FILING_TYPE_MAP: dict[str, str] = {
    "efileandserve": "eFile and Serve",
    "efile and serve": "eFile and Serve",
    "efile": "eFile Only",
    "efileonly": "eFile Only",
    "efile only": "eFile Only",
    "serve": "Service Only",
    "serviceonly": "Service Only",
    "service only": "Service Only",
}


def normalize_filing_type(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    val = str(raw).strip()
    if not val:
        return ""
    return _FILING_TYPE_MAP.get(val.lower().replace("_", " ").replace("-", " "), val)


def normalize_status(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, int):
        return _INT_STATUS_MAP.get(raw, f"Status {raw}")
    val = str(raw).strip()
    if not val:
        return ""
    if val.lstrip("-").isdigit():
        num = int(val)
        return _INT_STATUS_MAP.get(num, f"Status {num}")
    low = val.lower()
    mapping = {
        "unknown": "Unknown",
        "draft": "Draft",
        "submitted": "Submitted",
        "submitting": "Submitting",
        "submitted service": "Submitted Service",
        "submittedservice": "Submitted Service",
        "under review": "Under Review",
        "underreview": "Under Review",
        "reviewed": "Reviewed",
        "accepted": "Accepted",
        "manually accepted": "Manually Accepted",
        "manuallyaccepted": "Manually Accepted",
        "receipted": "Receipted",
        "served": "Served",
        "deferred": "Deferred",
        "granted": "Granted",
        "moot": "Moot",
        "denied": "Denied",
        "rejected": "Rejected",
        "returned for correction": "Returned For Correction",
        "returnedforcorrection": "Returned For Correction",
        "returned to filer": "Returned To Filer",
        "returnedtofiler": "Returned To Filer",
        "cancelled": "Cancelled",
        "canceled": "Cancelled",
        "submission failed": "Submission Failed",
        "submissionfailed": "Submission Failed",
        "efm exception": "EFM Exception",
        "efmexception": "EFM Exception",
        "unexpected error": "Unexpected Error",
        "unexpectederror": "Unexpected Error",
        "error": "Error",
        "other": "Other",
        "not handled": "Other",
        "nothandled": "Other",
    }
    return mapping.get(low, val)


def aggregate_envelope_status(filings: list[dict[str, Any]], fallback: Any = "", *, default: str = "Submitted") -> str:
    """Derive the highest-signal status across all filings inside a Tyler Tech envelope."""
    best = normalize_status(fallback)
    best_prio = _STATUS_PRIORITY.get(best, 0)
    for f in filings:
        st = normalize_status(f.get("status"))
        prio = _STATUS_PRIORITY.get(st, 20 if st else 0)
        if prio > best_prio:
            best = st
            best_prio = prio
    return best or default


def _str(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _float_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = re.sub(r"[^0-9.-]+", "", str(val))
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_filing_row(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single filing inside a Tyler envelope (history, draft, or details)."""
    raw_status = raw.get("status") if raw.get("status") is not None else raw.get("filingStatus")
    status = normalize_status(raw_status)
    raw_type = raw.get("type") if raw.get("type") is not None else raw.get("filingType")
    ftype = normalize_filing_type(raw_type)
    docs: list[dict[str, Any]] = []
    for key_name, default_cat in (
        ("leadDocument", "lead"),
        ("leadDocuments", "lead"),
        ("attachments", "attachment"),
        ("documents", "document"),
        ("stampedDocuments", "file_stamped"),
        ("originalDocuments", "original"),
    ):
        val = raw.get(key_name)
        items = [val] if isinstance(val, dict) else (val if isinstance(val, list) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            base_id = _str(
                item.get("documentId")
                or item.get("efmDocumentId")
                or item.get("id")
                or item.get("fileId")
                or item.get("documentKey")
                or item.get("url")
            )
            title = _str(
                item.get("description")
                or item.get("documentDescription")
                or item.get("filingComponentCodeDescription")
                or item.get("title")
                or item.get("originalFileName")
                or item.get("originalFilename")
                or item.get("fileName")
                or default_cat
            )
            filename = _str(
                item.get("originalFileName")
                or item.get("originalFilename")
                or item.get("fileName")
                or f"{title}.pdf"
            )
            transmitted_hash = _str(item.get("transmittedHash"))
            original_hash = _str(item.get("originalHash") or item.get("hash"))
            is_expired = bool(item.get("isExpired", False))

            # Live Tyler OfsEfsp details documents[] carry `transmittedHash` (file-stamped)
            # and `originalHash` (original submitted copy) downloaded via POST /api/document/download.
            if transmitted_hash or original_hash:
                if transmitted_hash and not is_expired:
                    docs.append(
                        {
                            "doc_id": f"{base_id or transmitted_hash[:16]}:stamped",
                            "category": "file_stamped",
                            "title": title,
                            "filename": filename,
                            "is_stamped": True,
                            "download_payload": transmitted_hash,
                            "security_description": _str(item.get("securityCodeDescription")),
                            "page_count": item.get("pageCount"),
                        }
                    )
                if original_hash and not is_expired:
                    docs.append(
                        {
                            "doc_id": f"{base_id or original_hash[:16]}:original",
                            "category": "original",
                            "title": title,
                            "filename": filename,
                            "is_stamped": False,
                            "download_payload": original_hash,
                            "security_description": _str(item.get("securityCodeDescription")),
                            "page_count": item.get("pageCount"),
                        }
                    )
                continue

            docs.append(
                {
                    "doc_id": base_id or filename,
                    "category": default_cat,
                    "title": title,
                    "filename": filename,
                    "is_stamped": bool(item.get("isFileStamped") or item.get("isStamped") or default_cat == "file_stamped"),
                    "download_payload": item,
                }
            )

    return {
        "efm_filing_id": _str(raw.get("efmFilingId") or raw.get("efmKey") or raw.get("filingId") or raw.get("id")),
        "filing_key": _str(raw.get("filingKey") or ""),
        "status": status,
        "filing_code": _str(raw.get("code") or raw.get("filingCode")),
        "filing_code_description": _str(raw.get("codeDescription") or raw.get("filingCodeDescription")),
        "filing_type": ftype,
        "description": _str(raw.get("description") or raw.get("filingDescription")),
        "client_ref": _str(
            raw.get("reference")
            or raw.get("filerReferenceNumber")
            or raw.get("clientReferenceNumber")
            or raw.get("referenceNumber")
        ),
        "submitted_date": _str(
            raw.get("submittedDate")
            or raw.get("submissionDate")
            or raw.get("timestampFilingSubmitted")
        ),
        "review_date": _str(
            raw.get("reviewDate")
            or raw.get("reviewedDate")
            or raw.get("timestampReviewFilingComplete")
        ),
        "comments_to_court": _str(
            raw.get("commentsToCourt")
            or raw.get("filerComments")
            or raw.get("filingComments")
            or raw.get("comment")
        ),
        "reviewer_comments": _str(
            raw.get("reviewerComments")
            or raw.get("reviewComments")
            or raw.get("rejectReason")
            or raw.get("rejectionReason")
        ),
        "courtesy_copy_email": _str(raw.get("courtesyCopyEmail") or raw.get("courtesyCopies")),
        "preliminary_copy_email": _str(raw.get("preliminaryCopyEmail") or raw.get("preliminaryCopies")),
        "can_cancel": bool(raw.get("canCancel", False)),
        "can_file_subsequent": bool(raw.get("canFileSubsequentAction", False)),
        "can_file_appeal": bool(raw.get("canFileAppeal", False)),
        "owned_by_firm": bool(raw.get("ownedByFirm", True)),
        "source": _str(raw.get("source")),
        "documents": docs,
        "raw": raw,
    }


def parse_history_envelope(raw: dict[str, Any], *, portal_code: str = "", default_status: str = "Submitted") -> dict[str, Any]:
    """Normalize one envelope card from `POST /api/filinghistory/filing/history` or `/drafts`."""
    filings_raw = raw.get("filings") if isinstance(raw.get("filings"), list) else []
    filings = [parse_filing_row(f) for f in filings_raw if isinstance(f, dict)]
    envelope_id = _str(raw.get("efmEnvelopeId") or raw.get("envelopeId"))
    envelope_key = _str(raw.get("envelopeKey"))
    raw_fallback = raw.get("envelopeStatus") if raw.get("envelopeStatus") is not None else raw.get("status")
    status = aggregate_envelope_status(filings, fallback=raw_fallback, default=default_status)

    reject_comments = [f["reviewer_comments"] for f in filings if f.get("reviewer_comments")]
    submission_err = _str(raw.get("submissionErrorMessage"))
    if submission_err and submission_err not in reject_comments:
        reject_comments.append(submission_err)

    return {
        "envelope_id": envelope_id or envelope_key,
        "efm_envelope_id": _str(raw.get("efmEnvelopeId")),
        "internal_envelope_id": _str(raw.get("envelopeId")),
        "envelope_key": envelope_key,
        "portal_code": portal_code,
        "status": status,
        "is_urgent": status in URGENT_STATUSES,
        "validation_status": _str(raw.get("validationStatus")),
        "location": _str(raw.get("location")),
        "location_description": _str(raw.get("locationDescription") or raw.get("location")),
        "case_category": _str(raw.get("caseCategory")),
        "case_category_description": _str(raw.get("caseCategoryDescription") or raw.get("caseCategory")),
        "case_type": _str(raw.get("caseType")),
        "case_type_description": _str(raw.get("caseTypeDescription") or raw.get("caseType")),
        "efm_case_key": _str(raw.get("efmCaseKey")),
        "case_number": _str(raw.get("caseNumber")),
        "case_style": _str(raw.get("caseStyle") or raw.get("name")),
        "case_judge": _str(raw.get("caseJudge")),
        "filing_attorney_name": _str(raw.get("filingAttorneyName")),
        "user_name": _str(raw.get("userName") or raw.get("userCreateFullName")),
        "submission_date": _str(raw.get("submissionDate")),
        "created_at": _str(raw.get("timestampCreate")),
        "deferred_until": _str(raw.get("deferredUntil")),
        "is_copy_enabled": bool(raw.get("isCopyEnabled", False)),
        "grace_period_expiration_date": _str(raw.get("gracePeriodExpirationDate")),
        "grace_period_is_valid": bool(raw.get("gracePeriodIsValid", False)),
        "submission_is_success": raw.get("submissionIsSuccess"),
        "submission_error_message": submission_err,
        "reject_reason": " | ".join(reject_comments),
        "efm_bulk_id": _str(raw.get("efmBulkId")),
        "details_hash": _str(raw.get("detailsHash")),
        "filings": filings,
        "filing_count": len(filings),
        "raw": raw,
    }


def parse_history_response(payload: dict[str, Any] | list[Any], *, portal_code: str = "", default_status: str = "Submitted") -> dict[str, Any]:
    """Parse `POST /api/filinghistory/filing/history` or `/drafts` response."""
    if isinstance(payload, list):
        rows = payload
        total = len(rows)
    elif isinstance(payload, dict):
        rows = payload.get("data") or payload.get("envelopes") or payload.get("widgetEnvelopes") or payload.get("widgetDrafts") or []
        total = int(payload.get("totalRowsInQuery") or len(rows))
    else:
        rows = []
        total = 0
    envelopes = [parse_history_envelope(r, portal_code=portal_code, default_status=default_status) for r in rows if isinstance(r, dict)]
    return {
        "total_rows": total,
        "count": len(envelopes),
        "envelopes": envelopes,
    }


def parse_service_recipient(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize an eService / Mail Service recipient entry from envelope details."""
    return {
        "recipient_name": _str(raw.get("recipientName") or raw.get("formattedName") or raw.get("name")),
        "recipient_email": _str(raw.get("email") or raw.get("emailAddress") or raw.get("contactInformation")),
        "associated_party": _str(raw.get("associatedParty") or raw.get("partyName")),
        "service_method": _str(raw.get("serviceMethod") or raw.get("method") or raw.get("serviceType")),
        "filing_code": _str(raw.get("filingCode") or raw.get("code")),
        "status": _str(raw.get("status") or raw.get("serviceStatus")),
        "sent_at": _str(raw.get("sentDate") or raw.get("servedDate") or raw.get("timestampCreate")),
        "opened_at": _str(raw.get("openedDate") or raw.get("viewedDate") or raw.get("dateOpened")),
        "is_opened": bool(raw.get("isOpened") or raw.get("openedDate") or raw.get("viewedDate")),
        "administrative_copy": _str(raw.get("administrativeCopy")),
        "raw": raw,
    }


def parse_envelope_details(
    payload: dict[str, Any],
    *,
    parties_payload: dict[str, Any] | None = None,
    portal_code: str = "",
) -> dict[str, Any]:
    """Parse `POST /api/envelope/details` (+ optional `GET /api/parties/all/get/{guid}`)."""
    env = payload.get("envelope") if isinstance(payload.get("envelope"), dict) else payload
    filings_src = (
        payload.get("filings")
        or env.get("filings")
        or payload.get("envelopeFilings")
        or []
    )
    filings = [parse_filing_row(f) for f in filings_src if isinstance(f, dict)]

    parties_src = (
        (parties_payload.get("parties") if isinstance(parties_payload, dict) else None)
        or payload.get("parties")
        or env.get("parties")
        or []
    )
    parties: list[dict[str, Any]] = []
    for p in parties_src:
        if not isinstance(p, dict):
            continue
        name = _str(p.get("formattedName") or p.get("businessName"))
        if not name:
            name = " ".join(
                x for x in (_str(p.get("nameFirst")), _str(p.get("nameMiddle")), _str(p.get("nameLast"))) if x
            ).strip()
        parties.append(
            {
                "party_id": _str(p.get("partyId") or p.get("efmKey")),
                "party_key": _str(p.get("partyKey")),
                "party_type": _str(p.get("partyType")),
                "name": name,
                "is_person": bool(p.get("isPerson", True)),
                "is_self_represented": bool(p.get("isSelfRepresented", False)),
                "lead_attorney_key": _str(p.get("leadAttorneyEfmKey")),
                "bar_number": _str(p.get("barNumber")),
                "email": _str(p.get("emailAddress") or p.get("serviceConsentEmail")),
                "eservice_consent_status": _str(p.get("eServiceConsentStatus")),
            }
        )

    service_src = (
        payload.get("serviceRecipients")
        or payload.get("services")
        or payload.get("serviceContacts")
        or env.get("serviceRecipients")
        or []
    )
    service_recipients = [parse_service_recipient(s) for s in service_src if isinstance(s, dict)]

    envelope_id = _str(env.get("efmEnvelopeId") or env.get("envelopeId"))
    envelope_key = _str(env.get("envelopeKey"))
    raw_env_status = env.get("envelopeStatus") if env.get("envelopeStatus") is not None else env.get("status")
    status = aggregate_envelope_status(filings, fallback=raw_env_status)
    reject_reason = _str(env.get("rejectReason"))
    if not reject_reason:
        reject_reason = " | ".join(f["reviewer_comments"] for f in filings if f.get("reviewer_comments"))

    fees_obj = payload.get("fees") if isinstance(payload.get("fees"), dict) else {}
    raw_fees_total = (
        payload.get("grandTotal")
        if payload.get("grandTotal") is not None
        else (
            payload.get("feesTotal")
            if payload.get("feesTotal") is not None
            else (env.get("feesTotal") if env.get("feesTotal") is not None else fees_obj.get("grandTotal"))
        )
    )
    fees_total = _float_or_none(raw_fees_total)
    waiver_selected = bool(
        payload.get("isFullyWaived")
        or env.get("waiver")
        or fees_obj.get("waiverSelected", False)
    )
    order_id = _str(payload.get("orderId") or fees_obj.get("orderId"))
    transaction_id = _str(payload.get("transactionId") or fees_obj.get("transactionId"))
    transaction_response = _str(payload.get("transactionResponse") or fees_obj.get("transactionResponse"))
    service_fees = _float_or_none(payload.get("serviceFees") if payload.get("serviceFees") is not None else fees_obj.get("serviceFees"))
    payment_account_name = _str(env.get("paymentAccountName") or fees_obj.get("paymentAccountName") or fees_obj.get("paymentAccount"))

    return {
        "envelope_id": envelope_id or envelope_key,
        "efm_envelope_id": _str(env.get("efmEnvelopeId")),
        "internal_envelope_id": _str(env.get("envelopeId")),
        "envelope_key": envelope_key,
        "portal_code": portal_code,
        "status": status,
        "is_urgent": status in URGENT_STATUSES,
        "status_date": _str(env.get("statusDate")),
        "validation_status": _str(env.get("validationStatus")),
        "location": _str(env.get("location")),
        "location_description": _str(env.get("locationDescription") or env.get("location")),
        "case_category": _str(env.get("caseCategory")),
        "case_type": _str(env.get("caseType")),
        "case_sub_type": _str(env.get("caseSubType")),
        "efm_case_key": _str(env.get("efmCaseKey")),
        "case_number": _str(env.get("caseNumber")),
        "case_style": _str(env.get("name") or env.get("caseStyle")),
        "case_judge": _str(env.get("caseJudge")),
        "is_protected_case": bool(env.get("isProtectedCase", False)),
        "user_name": _str(env.get("userCreateFullName")),
        "document_submitter_email": _str(env.get("documentSubmitterEmail")),
        "reject_reason": reject_reason,
        "filer_comments": _str(env.get("comment")),
        "notes": _str(env.get("notes")),
        "payment_account_key": _str(env.get("paymentAccountEfmKey")),
        "attorney_key": _str(env.get("attorneyEfmKey")),
        "filer_type": _str(env.get("filerType")),
        "fees_total": fees_total,
        "waiver_selected": waiver_selected,
        "order_id": order_id,
        "transaction_id": transaction_id,
        "transaction_response": transaction_response,
        "copied_from_envelope_id": _str(env.get("copiedFromEfmEnvelopeId") or env.get("copiedFromEnvelopeId")),
        "upcoming_hearing_date": _str(env.get("upcomingHearingDate")),
        "is_copy_enabled": bool(payload.get("isCopyEnabled", env.get("isCopyEnabled", False))),
        "parties": parties,
        "filings": filings,
        "service_recipients": service_recipients,
        "fee_summary": {
            "fees_total": fees_total,
            "service_fees": service_fees,
            "filing_fees": _float_or_none(fees_obj.get("filingFees")),
            "grand_total": _float_or_none(payload.get("grandTotal") or fees_obj.get("grandTotal")) or fees_total,
            "waiver_selected": waiver_selected,
            "payment_account_name": payment_account_name,
            "order_id": order_id,
            "transaction_id": transaction_id,
            "transaction_response": transaction_response,
        },
        "raw": payload,
    }


def parse_service_contacts(payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """Parse `POST /api/serviceContact/firm-public/get/`."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        addr = item.get("address") if isinstance(item.get("address"), dict) else {}
        out.append(
            {
                "service_contact_id": _str(item.get("serviceContactId") or item.get("efmKey")),
                "service_contact_key": _str(item.get("serviceContactKey")),
                "efm_key": _str(item.get("efmKey")),
                "formatted_name": _str(item.get("formattedName"))
                or " ".join(x for x in (_str(item.get("nameFirst")), _str(item.get("nameLast"))) if x).strip(),
                "first_name": _str(item.get("nameFirst")),
                "middle_name": _str(item.get("nameMiddle")),
                "last_name": _str(item.get("nameLast")),
                "email": _str(item.get("email")),
                "secondary_email": _str(item.get("secondaryEmail")),
                "firm_name": _str(item.get("contactFirmName") or item.get("firmName")),
                "phone_number": _str(item.get("phoneNumber")),
                "is_public": bool(item.get("isPublic", False)),
                "is_in_firm_master_list": bool(item.get("isInFirmMasterList", False)),
                "is_mail_service_contact": bool(item.get("isMailServiceContact", False)),
                "ineligible_for_electronic_service": bool(item.get("ineligibleForElectronicService", False)),
                "address": _str(addr.get("formattedAddress") or addr.get("addressLine1")),
            }
        )
    return out


def parse_payment_accounts(payload: list[Any] | dict[str, Any]) -> list[dict[str, Any]]:
    """Parse `GET /api/paymentaccount/all` safely (NEVER exposes unmasked card/bank numbers)."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        last4_raw = _str(item.get("cardLast4"))
        last4 = last4_raw[-4:] if last4_raw else ""
        waiver_type = _str(item.get("waiverType"))
        acct_type = _str(item.get("type"))
        out.append(
            {
                "identifier": _str(item.get("identifier")),
                "name": _str(item.get("name")),
                "type": acct_type,
                "payment_account_type_code": _str(item.get("paymentAccountTypeCode")),
                "is_waiver": bool(waiver_type) or "waiver" in acct_type.lower(),
                "waiver_type": waiver_type,
                "card_type": _str(item.get("cardType")),
                "card_last4": last4,
                "expiration_month": item.get("expirationMonth"),
                "expiration_year": item.get("expirationYear"),
                "is_active": bool(item.get("isActive", True)),
                "locations": list(item.get("locations") or []),
            }
        )
    return out


def parse_templates(payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """Parse `POST /api/template/filter/get/` or `GET /api/template/widget/get`."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "template_id": _str(item.get("templateId")),
                "template_key": _str(item.get("templateKey")),
                "name": _str(item.get("name")),
                "is_favorite": bool(item.get("isFavorite", False)),
                "is_initial": bool(item.get("isInitial", False)),
                "envelope_key": _str(item.get("envelopeKey")),
                "location": _str(item.get("location")),
                "location_description": _str(item.get("locationDescription") or item.get("location")),
                "case_category_description": _str(item.get("caseCategoryDescription")),
                "case_type_description": _str(item.get("caseTypeDescription")),
            }
        )
    return out


def parse_bookmarks(payload: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """Parse `POST /api/bookmark/filter/get/` or `GET /api/bookmark/widget/get`."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "bookmark_id": _str(item.get("bookmarkId") or item.get("id") or item.get("efmCaseKey")),
                "case_number": _str(item.get("caseNumber")),
                "case_style": _str(item.get("caseStyle") or item.get("caseTitle")),
                "location": _str(item.get("location")),
                "location_description": _str(item.get("locationDescription") or item.get("location")),
                "efm_case_key": _str(item.get("efmCaseKey")),
                "case_category": _str(item.get("caseCategoryDescription") or item.get("caseCategory")),
                "case_type": _str(item.get("caseTypeDescription") or item.get("caseType")),
            }
        )
    return out


def parse_location_extended_config(
    ext_cfg: dict[str, Any] | None,
    policy_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize Tyler court extended config + location policy (attachment size, waivers, redaction, eService)."""
    cfg = ext_cfg if isinstance(ext_cfg, dict) else {}
    pol = (policy_payload.get("data") if isinstance(policy_payload, dict) else None) or {}
    if not isinstance(pol, dict):
        pol = {}
    return {
        "court_identifier": _str(cfg.get("courtIdentifier")),
        "org_chart_name": _str(cfg.get("orgChartName")),
        "allow_initial": bool(cfg.get("allowInitial", True)),
        "allow_subsequent": bool(cfg.get("allowSubsequent", True)),
        "allow_service_on_initial": bool(cfg.get("allowServiceOnInitial", False)),
        "send_service_before_review": bool(cfg.get("sendServiceBeforeReview", False)),
        "allow_multiple_attorneys": bool(cfg.get("allowMultipleAttorneys", True)),
        "allow_hearing_date": bool(cfg.get("allowHearingDate", False)),
        "hearing_scheduling_enabled": bool(cfg.get("hearingSchedulingConfigurationEnabled", False)),
        "service_of_process_enabled": bool(cfg.get("serviceOfProcessEnabled", False)),
        "allow_redaction": bool(cfg.get("allowRedaction", False)),
        "enforce_redaction": bool(cfg.get("enforceRedaction", False)),
        "redaction_fee": _float_or_none(cfg.get("redactionFee")),
        "allow_waiver_on_redaction": bool(cfg.get("allowWaiverOnRedaction", False)),
        "partial_waiver_percentages": list(cfg.get("partialWaiverAvailableWaiverPercentages") or []),
        "eservice_consent_enabled": bool(cfg.get("eServiceConsentEnabled", False)),
        "prompt_for_confidential_documents": bool(cfg.get("promptForConfidentialDocuments", False)),
        "show_envelope_comment": bool(cfg.get("showEnvelopeComment", True)),
        "disallow_copying_envelope_multiple_times": bool(cfg.get("disallowCopyingEnvelopeMultipleTimes", False)),
        "allowed_credit_card_types": list(cfg.get("allowedCreditCardTypes") or []),
        "max_attachment_bytes": int(pol.get("maximumAllowedAttachmentSize") or DEFAULT_MAX_ATTACHMENT_BYTES),
        "max_envelope_bytes": int(pol.get("maximumAllowedMessageSize") or DEFAULT_MAX_ENVELOPE_BYTES),
        "efm_version": _str(pol.get("version")),
        "tenant": _str(pol.get("tenant")),
        "blackout_info": pol.get("blackoutInfo"),
    }


def parse_case_search_response(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse `POST /api/case/search` response."""
    resp = payload.get("response") if isinstance(payload.get("response"), dict) else {}
    rows = payload.get("data") if isinstance(payload.get("data"), list) else []
    cases: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        cases.append(
            {
                "case_number": _str(item.get("caseNumber")),
                "case_style": _str(item.get("caseStyle") or item.get("caseTitle")),
                "location": _str(item.get("location")),
                "location_description": _str(item.get("locationDescription") or item.get("location")),
                "efm_case_key": _str(item.get("efmCaseKey") or item.get("caseTrackingId")),
                "case_category": _str(item.get("caseCategoryDescription") or item.get("caseCategory")),
                "case_type": _str(item.get("caseTypeDescription") or item.get("caseType")),
                "case_judge": _str(item.get("caseJudge")),
                "filing_date": _str(item.get("caseFilingDate") or item.get("createdDate")),
            }
        )
    return {
        "count": len(cases),
        "cases": cases,
        "response_code": _str(resp.get("responseCode")),
        "error_message": _str(resp.get("responseErrorMessage")),
        "cms_error_code": _str(resp.get("cmsErrorCode")),
        "additional_info": _str(resp.get("additionalInfo")),
    }


def parse_filing_codes(payload: dict[str, Any] | list[Any], *, search: str = "", no_fee_only: bool = False) -> list[dict[str, Any]]:
    """Normalize Tyler OfsEfsp `/api/config/filingcode/...` rows with explicit Fee vs No-Fee flags."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    q = (search or "").strip().lower()
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        code = _str(item.get("code") or item.get("filingCode") or item.get("id"))
        name = _str(item.get("name") or item.get("description") or item.get("word") or code)
        fee = _float_or_none(item.get("fee") if item.get("fee") is not None else item.get("defaultFee"))
        is_no_fee = bool(
            (fee is not None and fee == 0.0)
            or "no fee" in name.lower()
            or "no-fee" in name.lower()
            or "fee waiver" in name.lower()
            or item.get("isNoFee") is True
            or item.get("isWaiver") is True
        )
        if no_fee_only and not is_no_fee:
            continue
        if q and q not in f"{code} {name}".lower():
            continue
        out.append(
            {
                "code": code,
                "name": name,
                "fee_usd": fee,
                "is_no_fee": is_no_fee,
                "is_waiver_form": bool(re.search(r"(fw[-_\s]?00[1-9]|fee\s*waiver)", f"{code} {name}", re.I)),
                "is_confidential_default": bool(item.get("isConfidential") or item.get("defaultConfidential")),
                "allow_multiple": bool(item.get("allowMultiple", True)),
            }
        )
    return out


def parse_config_items(payload: dict[str, Any] | list[Any], *, search: str = "") -> list[dict[str, Any]]:
    """Normalize generic Tyler OfsEfsp `/api/config/{documenttype,optionalservice,partytype}` items."""
    rows = payload if isinstance(payload, list) else (payload.get("data") if isinstance(payload, dict) else [])
    q = (search or "").strip().lower()
    out: list[dict[str, Any]] = []
    for item in rows or []:
        if not isinstance(item, dict):
            continue
        code = _str(item.get("code") or item.get("id") or item.get("efmCode"))
        name = _str(item.get("name") or item.get("description") or item.get("word") or code)
        if q and q not in f"{code} {name}".lower():
            continue
        entry: dict[str, Any] = {"code": code, "name": name}
        fee = _float_or_none(item.get("fee"))
        if fee is not None:
            entry["fee_usd"] = fee
        if "isRequired" in item:
            entry["is_required"] = bool(item["isRequired"])
        if "hasMultiplier" in item or "multiplier" in item:
            entry["has_multiplier"] = bool(item.get("hasMultiplier") or item.get("multiplier"))
        if "isConfidential" in item:
            entry["is_confidential"] = bool(item["isConfidential"])
        out.append(entry)
    return out
