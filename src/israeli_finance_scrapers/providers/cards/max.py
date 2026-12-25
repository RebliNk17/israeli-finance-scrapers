"""Pure HTTP browserless scraper for Max (Leumi Card).

Connects to Max's web REST API (`https://onlinelcapi.max.co.il`) using pure `httpx`,
requiring no headless browser and no mobile-device enrollment (so the Max mobile app
stays connected on the user's phone).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import UTC, datetime
from typing import Any

from israeli_finance_scrapers.base.base_scraper import BaseScraper
from israeli_finance_scrapers.base.exceptions import (
    AccountBlockedError,
    FinanceScraperError,
    InvalidCredentialsError,
    ScraperErrorType,
)
from israeli_finance_scrapers.models.bank import (
    Account,
    AccountType,
    InstallmentsInfo,
    Transaction,
    TransactionStatus,
    TransactionType,
)
from israeli_finance_scrapers.utils import (
    currency_from_amount_text,
    extract_number,
    normalize_currency,
    parse_il_date,
)

logger = logging.getLogger(__name__)

MAX_WEB_API_BASE_URL = "https://onlinelcapi.max.co.il"

# Max LoginStatus values from LoginResult:
_LOGIN_STATUS_SUCCESS = 0
_LOGIN_STATUS_PASSWORD_EXPIRED = 1
_LOGIN_STATUS_FAILED = 4

# Max LoginCode values indicating rejected credentials:
_INVALID_CREDENTIAL_CODES = (4, 11, 14, 15)

_INSTALLMENT_PLAN_NAMES = frozenset(
    {
        "תשלומים",
        "קרדיט",
        "קרדיט-מחוץ למסגרת",
    }
)

# Fields that may carry the purchase currency (ISO code, symbol, or ISO numeric code).
_ORIGINAL_CURRENCY_FIELDS = (
    "originalCurrency",
    "OriginalCurrency",
    "OriginalCurrencyCode",
    "OriginalCurrencyIso",
    "OriginalCurrencySymbol",
    "PurchaseCurrency",
    "DealCurrency",
)


def _original_currency(raw: dict[str, Any], payment_currency: str) -> str:
    """Return the purchase currency, which for a foreign charge differs from the bill's."""
    for field in _ORIGINAL_CURRENCY_FIELDS:
        curr = normalize_currency(raw.get(field), default=None)
        if curr:
            return curr
    orig_val = raw.get("originalAmount")
    if orig_val is None:
        orig_val = raw.get("OriginalAmount")
    return currency_from_amount_text(orig_val) or payment_currency


def _parse_optional_amount(val: Any) -> float | None:
    """Parse a numeric or currency-formatted amount, returning ``None`` when absent."""
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    s = (
        str(val)
        .replace("₪", "")
        .replace("$", "")
        .replace("€", "")
        .replace("£", "")
        .replace("¥", "")
        .replace(",", "")
        .strip()
    )
    if not s:
        return None
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    return float(m.group(0)) if m else None


def _build_memo(raw: dict[str, Any]) -> str | None:
    comments = str(raw.get("comments") or "").strip()
    transfer_party = str(raw.get("fundsTransferReceiverOrTransfer") or "").strip()
    transfer_comment = str(raw.get("fundsTransferComment") or "").strip()

    memo = comments
    if transfer_party:
        memo = f"{comments} {transfer_party}".strip() if comments else transfer_party
        if transfer_comment:
            memo = f"{memo}: {transfer_comment}"

    promo_club = raw.get("promotionClub")
    promo_amt = raw.get("promotionAmount")
    promo_parts = [
        str(v).strip() for v in (promo_club, promo_amt) if v is not None and str(v).strip() != ""
    ]
    if promo_parts:
        promo_str = ": ".join(promo_parts)
        memo = f"{memo} | {promo_str}" if memo else promo_str

    return memo or None


def _extract_card_balance_date(card: dict[str, Any]) -> str | None:
    cycles = card.get("CycleSummary")
    if not isinstance(cycles, list):
        return None
    for entry in cycles:
        if not isinstance(entry, dict):
            continue
        sym = str(entry.get("CurrencySymbol") or "")
        if "₪" in sym or normalize_currency(sym, default=None) == "ILS":
            dt = parse_il_date(str(entry.get("Date") or ""))
            if dt:
                return dt
    return None


class MaxScraper(BaseScraper):
    """Pure HTTP browserless scraper for Max via its web REST API."""

    provider_name = "max"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._sid: str = str(uuid.uuid4())
        self._cid: str = str(uuid.uuid4())
        self._version: str = ""
        self._token: str | None = None
        self._logged_in: bool = False

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "SID": self._sid,
            "CID": self._cid,
            "URF": "",
            "CAV": self._version,
        }
        if self.client is not None:
            xsrf = self.client.cookies.get("OnlineLC-XSRF-TOKEN")
            if xsrf:
                headers["X-OnlineLC-XSRF-TOKEN"] = xsrf
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _capture_token(self, headers: Any) -> None:
        tok = headers.get("Token")
        if tok:
            self._token = str(tok)

    async def login(self) -> None:
        """Authenticate against onlinelcapi.max.co.il using username and password."""
        if self.client is None:
            await self.initialize()
        assert self.client is not None

        username = self.credentials.get("username")
        password = self.credentials.get("password")
        if not username or not password:
            raise InvalidCredentialsError("Both 'username' and 'password' are required for Max")

        # 1. Bootstrap web API session and discover current client version (CAV)
        ctx_resp = await self.client.get(
            f"{MAX_WEB_API_BASE_URL}/api/registered/clientcontext",
            headers={"Accept": "application/json"},
        )
        if ctx_resp.status_code >= 400:
            raise FinanceScraperError(f"Max clientcontext failed with HTTP {ctx_resp.status_code}")
        if "application/json" not in (ctx_resp.headers.get("content-type") or "").lower():
            raise FinanceScraperError("Max clientcontext returned a non-JSON response")

        ctx_data = ctx_resp.json()
        ctx_res = ctx_data.get("Result") or {}
        if ctx_data.get("ReturnCode") != 0 or not isinstance(ctx_res.get("IsAuthenticated"), bool):
            raise FinanceScraperError("Max web API bootstrap context is unavailable")
        self._version = str(ctx_res.get("Version") or "")
        self._capture_token(ctx_resp.headers)

        # 2. Reset pre-login session state (issues ct2 cookie)
        off_resp = await self.client.post(
            f"{MAX_WEB_API_BASE_URL}/api/login/logoff",
            headers=self._headers(),
            json={"logoff": True},
        )
        if off_resp.status_code >= 400:
            raise FinanceScraperError(f"Max logoff failed with HTTP {off_resp.status_code}")
        self._capture_token(off_resp.headers)

        # 3. Authenticate with username and password
        self._sid = str(uuid.uuid4())
        raw_id = self.credentials.get("id")
        login_resp = await self.client.post(
            f"{MAX_WEB_API_BASE_URL}/api/login/login",
            headers=self._headers(),
            json={
                "username": str(username).strip(),
                "password": str(password),
                "id": str(raw_id).strip() if raw_id else None,
            },
        )
        if login_resp.status_code >= 400:
            raise FinanceScraperError(f"Max login failed with HTTP {login_resp.status_code}")
        if "application/json" not in (login_resp.headers.get("content-type") or "").lower():
            raise FinanceScraperError("Max login returned a non-JSON response or challenge")
        self._capture_token(login_resp.headers)

        login_data = login_resp.json()
        return_code = login_data.get("ReturnCode")
        rc_desc = str(login_data.get("RcDesc") or "").strip()
        login_res = login_data.get("Result") or {}
        login_status = login_res.get("LoginStatus")
        login_code = login_res.get("LoginCode")

        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "Max web login: ReturnCode=%s LoginStatus=%s LoginCode=%s RcDesc=%s",
                return_code,
                login_status,
                login_code,
                rc_desc or None,
            )

        if return_code == 0 and login_status == _LOGIN_STATUS_SUCCESS:
            self._logged_in = True
            return

        if login_status == _LOGIN_STATUS_PASSWORD_EXPIRED:
            raise FinanceScraperError(
                rc_desc or "Max password expired and must be renewed",
                error_type=ScraperErrorType.CHANGE_PASSWORD,
            )

        if any(w in rc_desc for w in ("נחסם", "נעול", "ננעל")):
            raise AccountBlockedError(rc_desc)

        if (
            (login_status == _LOGIN_STATUS_FAILED and login_code in _INVALID_CREDENTIAL_CODES)
            or "שגויים" in rc_desc
            or "אינם נכונים" in rc_desc
        ):
            raise InvalidCredentialsError(
                f"{rc_desc or 'Invalid Max username or password'} "
                f"(LoginStatus={login_status}, LoginCode={login_code})"
            )

        raise FinanceScraperError(
            f"Max login failed (ReturnCode={return_code}, LoginStatus={login_status}, "
            f"LoginCode={login_code}): {rc_desc or 'no message'}"
        )

    async def _fetch_categories(self) -> dict[int, str]:
        assert self.client is not None
        resp = await self.client.get(
            f"{MAX_WEB_API_BASE_URL}/api/contents/getCategories",
            headers=self._headers(),
        )
        if (
            resp.status_code >= 400
            or "application/json" not in (resp.headers.get("content-type") or "").lower()
        ):
            return {}
        data = resp.json()
        items = data.get("result") if data.get("result") is not None else data.get("Result")
        if not isinstance(items, list):
            return {}
        out: dict[int, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            cid = item.get("id")
            name = str(item.get("name") or "").strip()
            if isinstance(cid, int) and name:
                out[cid] = name
        return out

    async def fetch_data(self) -> None:
        """Fetch all cards and monthly transactions from Max's web REST API."""
        if not self._logged_in:
            raise FinanceScraperError("Must login before fetching Max data")
        assert self.client is not None

        categories = await self._fetch_categories()

        home_resp = await self.client.get(
            f"{MAX_WEB_API_BASE_URL}/api/registered/getHomePageData",
            headers=self._headers(),
        )
        if home_resp.status_code >= 400:
            raise FinanceScraperError(
                f"Max getHomePageData failed with HTTP {home_resp.status_code}"
            )
        home_data = home_resp.json()
        cards = (((home_data.get("Result") or {}).get("UserCards")) or {}).get("Cards") or []

        accounts_by_num: dict[str, Account] = {}
        for c in cards:
            if not isinstance(c, dict):
                continue
            cnum = str(c.get("Last4Digits") or "").strip()
            if not cnum:
                continue
            limit = extract_number(c.get("CreditLimit"), None)
            otb = extract_number(c.get("OpenToBuy"), None)
            if limit is not None and otb is not None:
                used = round(limit - otb, 2)
                balance: float | None = 0.0 if used == 0 else -used
            else:
                balance = None
            accounts_by_num[cnum] = Account(
                account_number=cnum,
                account_type=AccountType.CREDIT_CARD,
                balance=balance,
                balance_date=_extract_card_balance_date(c),
                credit_limit=limit,
                open_to_buy=otb,
                currency="ILS",
                txns=[],
            )

        now = datetime.now(UTC)
        resolver = getattr(self.options, "resolved_start_date", None)
        if callable(resolver):
            start_iso: str | None = str(resolver())
            start_dt = datetime.fromisoformat(start_iso).replace(tzinfo=UTC)
        elif self.options.start_date:
            start_iso = self.options.start_date[:10]
            start_dt = datetime.fromisoformat(start_iso).replace(tzinfo=UTC)
        else:
            start_iso = None
            start_dt = datetime(now.year - 1, now.month, 1, tzinfo=UTC)

        months: list[tuple[int, int]] = []
        cur_y, cur_m = start_dt.year, start_dt.month
        end_m = now.month + 1
        end_y = now.year + (1 if end_m > 12 else 0)
        if end_m > 12:
            end_m -= 12
        while (cur_y, cur_m) <= (end_y, end_m):
            months.append((cur_y, cur_m))
            cur_m += 1
            if cur_m > 12:
                cur_m = 1
                cur_y += 1

        seen_txns: dict[str, set[tuple[str | None, str, float, int | None, str]]] = {
            cnum: set() for cnum in accounts_by_num
        }

        for cur_y, cur_m in months:
            filter_data = json.dumps(
                {
                    "userIndex": -1,
                    "cardIndex": -1,
                    "monthView": True,
                    "date": f"{cur_y}-{cur_m}-01",
                    "dates": {"startDate": "0", "endDate": "0"},
                    "bankAccount": {"bankAccountIndex": -1, "cards": None},
                },
                separators=(",", ":"),
            )
            txns_resp = await self.client.get(
                f"{MAX_WEB_API_BASE_URL}/api/registered/transactionDetails/getTransactionsAndGraphs",
                params={"filterData": filter_data, "firstCallCardIndex": "-1"},
                headers=self._headers(),
            )
            if txns_resp.status_code >= 400:
                raise FinanceScraperError(
                    f"Max getTransactionsAndGraphs ({cur_y}-{cur_m:02d}) failed "
                    f"with HTTP {txns_resp.status_code}"
                )
            txns_payload = txns_resp.json()
            res_obj = txns_payload.get("result") or txns_payload.get("Result") or {}
            raw_txns = res_obj.get("transactions") or res_obj.get("Transactions") or []

            for raw_item in raw_txns:
                if not isinstance(raw_item, dict):
                    continue
                if not str(raw_item.get("planName") or "").strip():
                    continue
                cnum = str(raw_item.get("shortCardNumber") or "").strip()
                if not cnum:
                    continue
                txn = self._map_txn(raw_item, categories)
                if txn is None:
                    continue
                effective_dt = txn.processed_date if txn.installments else txn.date
                if start_iso and (effective_dt or txn.date) < start_iso:
                    continue

                if cnum not in accounts_by_num:
                    accounts_by_num[cnum] = Account(
                        account_number=cnum,
                        account_type=AccountType.CREDIT_CARD,
                        currency="ILS",
                        txns=[],
                    )
                    seen_txns[cnum] = set()

                dedup_key = (
                    txn.identifier,
                    txn.date,
                    txn.charged_amount,
                    txn.installments.number if txn.installments else None,
                    txn.description,
                )
                if dedup_key not in seen_txns[cnum]:
                    seen_txns[cnum].add(dedup_key)
                    accounts_by_num[cnum].txns.append(txn)

        self.accounts = list(accounts_by_num.values())

    @staticmethod
    def _map_txn(
        raw: dict[str, Any],
        categories: dict[int, str] | None = None,
    ) -> Transaction | None:
        pdate_raw = raw.get("purchaseDate")
        pdate = parse_il_date(str(pdate_raw)) if pdate_raw else None
        if not pdate:
            return None

        pay_date_raw = raw.get("paymentDate")
        is_pending = pay_date_raw is None or str(pay_date_raw).strip() == ""
        status = TransactionStatus.PENDING if is_pending else TransactionStatus.COMPLETED
        processed_date = pdate if is_pending else (parse_il_date(str(pay_date_raw)) or pdate)

        actual_parsed = _parse_optional_amount(raw.get("actualPaymentAmount"))
        orig_parsed = _parse_optional_amount(raw.get("originalAmount"))

        payment_currency = (
            normalize_currency(raw.get("paymentCurrency"), default=None)
            or currency_from_amount_text(raw.get("actualPaymentAmount"))
            or "ILS"
        )
        currency = _original_currency(raw, payment_currency)

        if is_pending and not actual_parsed:
            # Not billed yet, so the purchase amount stands in for the charge. A foreign one is
            # in another currency: 0 until Max converts it, or ¥10,000 would read as ₪10,000.
            actual_amt = (orig_parsed or 0.0) if currency == payment_currency else 0.0
        elif actual_parsed is not None:
            # Completed charge: preserve 0.0 when a charge was discounted/waived to zero.
            actual_amt = actual_parsed
        else:
            actual_amt = orig_parsed if orig_parsed is not None else 0.0

        orig_amt = orig_parsed if orig_parsed is not None else actual_amt

        # Max reports charges as positive numbers and refunds as negative numbers.
        charged_amount = 0.0 if actual_amt == 0 else -actual_amt
        if orig_amt == 0:
            original_amount = 0.0
        elif actual_amt < 0 or (actual_amt == 0 and orig_amt < 0):
            original_amount = abs(orig_amt)
        else:
            original_amount = -abs(orig_amt)

        desc = str(raw.get("merchantName") or "").strip()
        comments = str(raw.get("comments") or "").strip()
        memo = _build_memo(raw)

        cat_id = raw.get("categoryId")
        category: str | None = None
        if categories and isinstance(cat_id, int):
            category = categories.get(cat_id)
        if not category:
            category = str(raw.get("categoryName") or "").strip() or None

        plan_name = str(raw.get("planName") or "").replace("\t", " ").strip()
        plan_type_id = raw.get("planTypeId")
        is_installment_plan = plan_name in _INSTALLMENT_PLAN_NAMES or plan_type_id in (2, 3)

        installments: InstallmentsInfo | None = None
        if comments and (("תשלום" in comments and "מתוך" in comments) or is_installment_plan):
            nums = re.findall(r"\d+", comments)
            if len(nums) >= 2:
                installments = InstallmentsInfo(number=int(nums[0]), total=int(nums[1]))

        t_type = (
            TransactionType.INSTALLMENTS
            if (installments is not None or is_installment_plan)
            else TransactionType.NORMAL
        )

        deal_data = raw.get("dealData")
        arn_raw = deal_data.get("arn") if isinstance(deal_data, dict) else None
        arn = str(arn_raw or raw.get("arn") or "").strip()
        ident = arn if arn and not arn.startswith(("undefined", "null")) else None

        return Transaction(
            identifier=ident,
            date=pdate,
            processed_date=processed_date,
            original_amount=original_amount,
            original_currency=currency,
            charged_amount=charged_amount,
            charged_currency=payment_currency,
            description=desc,
            memo=memo,
            status=status,
            type=t_type,
            installments=installments,
            category=category,
            raw_data=raw,
        )
