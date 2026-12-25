"""Unit tests for MaxScraper (onlinelcapi.max.co.il web REST API)."""

from __future__ import annotations

import json

import httpx
import pytest

from israeli_finance_scrapers import (
    AccountType,
    ScraperOptions,
    TransactionStatus,
    TransactionType,
    create_scraper,
)
from israeli_finance_scrapers.providers.cards.max import MaxScraper


@pytest.mark.asyncio
async def test_max_web_api_login_and_scrape() -> None:
    seen_sids: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/registered/clientcontext":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={
                    "Result": {
                        "IsAuthenticated": False,
                        "Version": "V4.228-RC.4.836",
                    },
                    "ReturnCode": 0,
                    "RcDesc": None,
                },
            )
        if path == "/api/login/logoff":
            seen_sids.append(req.headers["SID"])
            assert req.headers["CAV"] == "V4.228-RC.4.836"
            return httpx.Response(204, headers={"Token": "prelogin-tok"})
        if path == "/api/login/login":
            seen_sids.append(req.headers["SID"])
            assert req.headers["Authorization"] == "Bearer prelogin-tok"
            body = json.loads(req.content.decode())
            assert body == {"username": "user@example.com", "password": "secret", "id": None}
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={
                    "Result": {"LoginStatus": 0, "LoginCode": 0},
                    "ReturnCode": 0,
                    "RcDesc": None,
                },
            )
        if path == "/api/contents/getCategories":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={
                    "result": [
                        {"id": 1, "name": "מזון"},
                        {"id": 2, "name": "מסעדות"},
                    ],
                    "returnCode": 0,
                },
            )
        if path == "/api/registered/getHomePageData":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={
                    "Result": {
                        "UserCards": {
                            "Cards": [
                                {
                                    "Last4Digits": "1234",
                                    "CreditLimit": 10000.0,
                                    "OpenToBuy": 6000.0,
                                    "CycleSummary": [
                                        {
                                            "Date": "2026-10-10T00:00:00",
                                            "CurrencySymbol": "₪",
                                        }
                                    ],
                                }
                            ]
                        }
                    }
                },
            )
        if path == "/api/registered/transactionDetails/getTransactionsAndGraphs":
            filter_data = json.loads(req.url.params["filterData"])
            if filter_data["date"] == "2026-10-01":
                return httpx.Response(
                    200,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    json={
                        "result": {
                            "transactions": [
                                # Summary row without planName -> ignored
                                {"shortCardNumber": "1234", "planName": ""},
                                {
                                    "shortCardNumber": "1234",
                                    "paymentDate": "2026-10-10T00:00:00",
                                    "purchaseDate": "2026-09-28T10:00:00",
                                    "actualPaymentAmount": 150.0,
                                    "paymentCurrency": 376,
                                    "originalCurrency": "ILS",
                                    "originalAmount": 450.0,
                                    "planName": "תשלומים",
                                    "planTypeId": 2,
                                    "comments": "תשלום 1 מתוך 3",
                                    "merchantName": "חנות לדוגמה",
                                    "categoryId": 1,
                                    "dealData": {"arn": "arn-111"},
                                },
                                {
                                    "shortCardNumber": "1234",
                                    "paymentDate": None,
                                    "purchaseDate": "2026-10-20T09:00:00",
                                    "actualPaymentAmount": None,
                                    "paymentCurrency": 376,
                                    "originalCurrency": "ILS",
                                    "originalAmount": 22.5,
                                    "planName": "רגילה",
                                    "planTypeId": 1,
                                    "comments": "",
                                    "merchantName": "קפה לדוגמה",
                                    "categoryId": 2,
                                    "dealData": {"arn": "arn-222"},
                                },
                            ]
                        }
                    },
                )
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json; charset=utf-8"},
                json={"result": {"transactions": []}},
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scraper = create_scraper(
            "max",
            {"username": "user@example.com", "password": "secret"},
            ScraperOptions(start_date="2026-09-01"),
            client=client,
        )
        res = await scraper.scrape()

    assert res.success is True
    assert len(seen_sids) == 2 and seen_sids[0] != seen_sids[1]
    assert len(res.accounts) == 1

    acc = res.accounts[0]
    assert acc.account_number == "1234"
    assert acc.account_type == AccountType.CREDIT_CARD
    assert acc.credit_limit == 10000.0
    assert acc.open_to_buy == 6000.0
    assert acc.balance == -4000.0
    assert acc.balance_date == "2026-10-10"
    assert len(acc.txns) == 2

    t0 = acc.txns[0]
    assert t0.identifier == "arn-111"
    assert t0.charged_amount == -150.0
    assert t0.original_amount == -450.0
    assert t0.category == "מזון"
    assert t0.type == TransactionType.INSTALLMENTS
    assert t0.installments is not None
    assert (t0.installments.number, t0.installments.total) == (1, 3)

    t1 = acc.txns[1]
    assert t1.status == TransactionStatus.PENDING
    assert t1.charged_amount == -22.5
    assert t1.original_amount == -22.5
    assert t1.category == "מסעדות"


def _max_item(**extra: object) -> dict[str, object]:
    return {
        "shortCardNumber": "1234",
        "merchantName": "SEVEN BANK",
        "purchaseDate": "2026-10-01T10:00:00",
        "paymentDate": "2026-11-10T00:00:00",
        "planName": "רגילה",
        "planTypeId": 1,
        "comments": "",
        **extra,
    }


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        # A foreign purchase billed in shekels: the purchase currency is not the bill's.
        (
            {
                "paymentCurrency": 376,
                "actualPaymentAmount": "₪195.00",
                "originalAmount": 10000.0,
                "originalCurrency": "JPY",
            },
            (-195.0, -10000.0, "JPY"),
        ),
        # The purchase currency carried only as a symbol on the original amount.
        (
            {"paymentCurrency": 376, "actualPaymentAmount": "₪195.00", "originalAmount": "¥10,000"},
            (-195.0, -10000.0, "JPY"),
        ),
        # A numeric purchase currency code outside USD/EUR/GBP.
        (
            {
                "paymentCurrency": 376,
                "actualPaymentAmount": "₪36.40",
                "originalAmount": 8.5,
                "originalCurrency": 756,
            },
            (-36.4, -8.5, "CHF"),
        ),
        # A dollar-billed charge: no separate purchase currency, the bill's applies.
        (
            {
                "paymentCurrency": 840,
                "actualPaymentAmount": "$12.00",
                "originalAmount": 12.0,
                "originalCurrency": None,
            },
            (-12.0, -12.0, "USD"),
        ),
        # A plain shekel charge.
        (
            {
                "paymentCurrency": 376,
                "actualPaymentAmount": 22.5,
                "originalAmount": 22.5,
                "originalCurrency": "ILS",
            },
            (-22.5, -22.5, "ILS"),
        ),
        # A completed monthly fee waived/discounted to zero bills 0, not originalAmount.
        (
            {
                "paymentCurrency": 376,
                "actualPaymentAmount": 0.0,
                "originalAmount": 19.9,
                "originalCurrency": "ILS",
            },
            (0.0, -19.9, "ILS"),
        ),
        # A refund reports positive amounts.
        (
            {
                "paymentCurrency": 376,
                "actualPaymentAmount": -50.0,
                "originalAmount": -50.0,
                "originalCurrency": "ILS",
            },
            (50.0, 50.0, "ILS"),
        ),
    ],
)
def test_max_amounts_and_foreign_currency(extra: dict[str, object], expected: tuple) -> None:
    txn = MaxScraper._map_txn(_max_item(**extra))
    assert txn is not None
    assert (txn.charged_amount, txn.original_amount, txn.original_currency) == expected


@pytest.mark.parametrize(
    ("extra", "charged", "currency"),
    [
        # Not converted yet: the yen amount is not a shekel charge.
        ({"originalAmount": 10000.0, "originalCurrency": "JPY"}, 0.0, "ILS"),
        ({"originalAmount": "¥10,000", "actualPaymentAmount": 0.0}, 0.0, "ILS"),
        # Already converted, or billed in the purchase's own currency: the amount is known.
        (
            {"originalAmount": 10000.0, "originalCurrency": "JPY", "actualPaymentAmount": 195.0},
            -195.0,
            "ILS",
        ),
        ({"originalAmount": 12.0, "originalCurrency": "USD", "paymentCurrency": 840}, -12.0, "USD"),
        ({"originalAmount": 22.5, "originalCurrency": "ILS"}, -22.5, "ILS"),
    ],
)
def test_max_pending_foreign_charge(
    extra: dict[str, object], charged: float, currency: str
) -> None:
    txn = MaxScraper._map_txn(_max_item(**{"paymentDate": None, **extra}))
    assert txn is not None
    assert txn.status == TransactionStatus.PENDING
    assert (txn.charged_amount, txn.charged_currency) == (charged, currency)


def test_max_charged_currency_is_the_bills() -> None:
    usd = MaxScraper._map_txn(
        _max_item(paymentCurrency=840, actualPaymentAmount=12.0, originalAmount=12.0)
    )
    assert usd is not None
    assert (usd.charged_amount, usd.charged_currency) == (-12.0, "USD")


def _login_handler(login_payload: dict[str, object]):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/api/registered/clientcontext":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                json={"Result": {"IsAuthenticated": False, "Version": "V4.228"}, "ReturnCode": 0},
            )
        if path == "/api/login/logoff":
            return httpx.Response(204)
        if path == "/api/login/login":
            return httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                json=login_payload,
            )
        return httpx.Response(404)

    return handler


@pytest.mark.parametrize(
    ("login_payload", "error_type", "message_part"),
    [
        (
            {"ReturnCode": 0, "Result": {"LoginStatus": 4, "LoginCode": 11}, "RcDesc": None},
            "INVALID_CREDENTIALS",
            "LoginCode=11",
        ),
        (
            {"ReturnCode": 0, "Result": {"LoginStatus": 1, "LoginCode": 0}, "RcDesc": None},
            "CHANGE_PASSWORD",
            "expired",
        ),
        (
            {
                "ReturnCode": 0,
                "Result": {"LoginStatus": 4, "LoginCode": 99},
                "RcDesc": "החשבון נחסם",
            },
            "ACCOUNT_BLOCKED",
            "נחסם",
        ),
        (
            {
                "ReturnCode": 9,
                "Result": {"LoginStatus": 99, "LoginCode": 0},
                "RcDesc": "System maintenance",
            },
            "GENERAL_ERROR",
            "System maintenance",
        ),
    ],
)
@pytest.mark.asyncio
async def test_max_login_failure_classification(
    login_payload: dict[str, object], error_type: str, message_part: str
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_login_handler(login_payload))
    ) as client:
        scraper = create_scraper("max", {"username": "u", "password": "p"}, client=client)
        res = await scraper.scrape()

    assert res.success is False
    assert res.error_type == error_type
    assert message_part in (res.error_message or "")


@pytest.mark.asyncio
async def test_max_debug_log_shows_codes_not_credentials(caplog) -> None:
    payload = {"ReturnCode": 0, "Result": {"LoginStatus": 4, "LoginCode": 11}, "RcDesc": "bad"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(_login_handler(payload))) as client:
        scraper = create_scraper(
            "max", {"username": "me@example.com", "password": "s3cret!"}, client=client
        )
        with caplog.at_level("DEBUG", logger="israeli_finance_scrapers.providers.cards.max"):
            res = await scraper.scrape()

    assert res.error_type == "INVALID_CREDENTIALS"
    assert "LoginStatus=4" in (res.error_message or "")
    assert "LoginCode=11" in caplog.text
    assert "me@example.com" not in caplog.text and "s3cret!" not in caplog.text
