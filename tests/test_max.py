"""Unit tests for MaxScraper."""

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


@pytest.mark.asyncio
async def test_max_registered_device_login_and_scrape() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/C391/post"):
            return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0, "MId": 391}})
        if path.endswith("/C305/post"):
            return httpx.Response(
                200,
                json={
                    "DO": {
                        "Gen": {
                            "UAuth": True,
                            "Status": 0,
                            "RC": 0,
                            "NewSId": "sid-rotated-1",
                        },
                        "DLCards": [
                            {
                                "Index": 0,
                                "Number": "1234",
                                "Name": "max executive",
                                "Balance": "יתרת מסגרת:\n₪6,000.00 מתוך ₪10,000.00",
                            }
                        ],
                    },
                    "CR": {"RS": 0, "MId": 305},
                },
            )
        if path.endswith("/C382/post"):
            body = json.loads(req.content.decode())
            month = (body.get("vars") or {}).get("month")
            if month == "102026":
                return httpx.Response(
                    200,
                    json={
                        "DO": {
                            "Gen": {"Status": 0, "RC": 0},
                            "Trans": {
                                "ListCycleDate": [
                                    {"Type": 1, "TotalTitle": "חיוב ב-10.10.26"},
                                    {
                                        "Type": 0,
                                        "CNum": "1234",
                                        "TId": "arn-111",
                                        "OriginalARN": "arn-111",
                                        "MerchantDescription": "חנות לדוגמה",
                                        "CName": "מזון",
                                        "PaymentCurrency": 376,
                                        "PaymentDate": "2026-10-10 00:00:00",
                                        "PurchaseDateTime": "2026-09-28T10:00:00",
                                        "ActualPayment": "₪150.00",
                                        "OriginalAmountDouble": 450.0,
                                        "PlanDesc": "תשלומים",
                                        "Comments": "תשלום 1 מתוך 3",
                                    },
                                ],
                                "ListApprovals": [
                                    {
                                        "Type": 0,
                                        "CNum": "1234",
                                        "TId": "arn-222",
                                        "OriginalARN": "arn-222",
                                        "MerchantDescription": "קפה לדוגמה",
                                        "CName": "מסעדות",
                                        "PaymentCurrency": 376,
                                        "PurchaseDateTime": "2026-10-20T09:00:00",
                                        "ActualPayment": "₪22.50",
                                        "OriginalAmountDouble": 22.5,
                                        "PlanDesc": "רגילה",
                                        "Comments": "",
                                    }
                                ],
                            },
                        },
                        "CR": {"RS": 0, "MId": 382},
                    },
                )
            return httpx.Response(200, json={"DO": {"Trans": {}}, "CR": {"RS": 0, "MId": 382}})
        return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scraper = create_scraper(
            "max",
            {"username": "user@example.com", "password": "secret"},
            ScraperOptions(start_date="2026-09-01"),
            client=client,
        )
        res = await scraper.scrape()

    assert res.success is True
    assert len(res.accounts) == 1
    acc = res.accounts[0]
    assert acc.account_number == "1234"
    assert acc.account_type == AccountType.CREDIT_CARD
    assert acc.credit_limit == 10000.0
    assert acc.open_to_buy == 6000.0
    assert acc.balance == -4000.0
    assert len(acc.txns) == 2

    t0 = acc.txns[0]
    assert t0.identifier == "arn-111"
    assert t0.charged_amount == -150.0
    assert t0.original_amount == -450.0
    assert t0.type == TransactionType.INSTALLMENTS
    assert t0.installments is not None
    assert (t0.installments.number, t0.installments.total) == (1, 3)

    t1 = acc.txns[1]
    assert t1.status == TransactionStatus.PENDING
    assert t1.charged_amount == -22.5


@pytest.mark.asyncio
async def test_max_random_device_id_and_one_time_enrollment() -> None:
    s1 = create_scraper("max", {"username": "u", "password": "p"})
    s2 = create_scraper("max", {"username": "u", "password": "p"})
    assert s1._did.startswith("LC_")
    assert s1._did != s2._did
    assert s1._fpr != s2._fpr

    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/C391/post"):
            return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0, "MId": 391}})
        if path.endswith("/C305/post"):
            return httpx.Response(
                200,
                json={
                    "DO": {
                        "Gen": {
                            "UAuth": True,
                            "Status": -1,
                            "RC": 34,
                            "FailProcess": 5,
                        }
                    },
                    "CR": {"RS": 0, "MId": 305},
                },
            )
        if path.endswith("/C660/post"):
            return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0, "MId": 660}})
        if path.endswith("/C661/post"):
            return httpx.Response(
                200,
                json={"DO": {"ScreenId": 3, "Gen": {"RC": 0}}, "CR": {"RS": 0, "MId": 661}},
            )
        if path.endswith("/C666/post"):
            return httpx.Response(
                200,
                json={
                    "DO": {
                        "DO305": {
                            "Gen": {"UAuth": True, "Status": 0, "RC": 0, "NewSId": "sid-enrolled"},
                            "DLCards": [
                                {
                                    "Index": 0,
                                    "Number": "9999",
                                    "Name": "max card",
                                    "Balance": "יתרת מסגרת:\n₪7,000.00 מתוך ₪10,000.00",
                                }
                            ],
                        }
                    },
                    "CR": {"RS": 0, "MId": 666},
                },
            )
        if path.endswith("/C382/post"):
            return httpx.Response(200, json={"DO": {"Trans": {}}, "CR": {"RS": 0, "MId": 382}})
        return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0}})

    async def resolve_otp() -> str:
        return "123456"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scraper = create_scraper(
            "max",
            {"username": "user@example.com", "password": "secret"},
            ScraperOptions(start_date="2026-10-01", otp_code_resolver=resolve_otp),
            client=client,
        )
        res = await scraper.scrape()

    assert res.success is True
    assert scraper.refreshed_long_term_token is not None
    tok = json.loads(scraper.refreshed_long_term_token)
    assert tok["dId"].startswith("LC_")
    assert len(tok["fpr"]) == 64


def _max_item(**extra) -> dict:
    return {
        "Type": 0,
        "CNum": "1234",
        "MerchantDescription": "SEVEN BANK",
        "PurchaseDateTime": "2026-10-01T10:00:00",
        "PaymentDate": "2026-11-10 00:00:00",
        "PlanDesc": "רגילה",
        "Comments": "",
        **extra,
    }


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        # A foreign purchase billed in shekels: the purchase currency is not the bill's.
        (
            {
                "PaymentCurrency": 376,
                "ActualPayment": "₪195.00",
                "OriginalAmountDouble": 10000.0,
                "OriginalCurrency": "JPY",
            },
            (-195.0, -10000.0, "JPY"),
        ),
        # The purchase currency carried only as a symbol on the original amount.
        (
            {"PaymentCurrency": 376, "ActualPayment": "₪195.00", "OriginalAmount": "¥10,000"},
            (-195.0, -10000.0, "JPY"),
        ),
        # A numeric purchase currency code outside the old four-currency table.
        (
            {
                "PaymentCurrency": 376,
                "ActualPayment": "₪36.40",
                "OriginalAmountDouble": 8.5,
                "OriginalCurrency": 756,
            },
            (-36.4, -8.5, "CHF"),
        ),
        # A dollar-billed charge: no separate purchase currency, the bill's applies.
        (
            {"PaymentCurrency": 840, "ActualPayment": "$12.00", "OriginalAmountDouble": 12.0},
            (-12.0, -12.0, "USD"),
        ),
        # A plain shekel charge.
        (
            {"PaymentCurrency": 376, "ActualPayment": "₪22.50", "OriginalAmountDouble": 22.5},
            (-22.5, -22.5, "ILS"),
        ),
    ],
)
def test_max_foreign_currency(extra: dict, expected: tuple) -> None:
    from israeli_finance_scrapers.providers.cards.max import MaxScraper

    txn = MaxScraper._map_txn(_max_item(**extra), TransactionStatus.COMPLETED)
    assert txn is not None
    assert (txn.charged_amount, txn.original_amount, txn.original_currency) == expected


def _login_handler(c305_gen: dict, c661_do: dict):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.endswith("/C305/post"):
            return httpx.Response(200, json={"DO": {"Gen": c305_gen}, "CR": {"RS": 0}})
        if path.endswith("/C661/post"):
            return httpx.Response(200, json={"DO": c661_do, "CR": {"RS": 0}})
        return httpx.Response(200, json={"DO": {}, "CR": {"RS": 0}})

    return handler


_UNREGISTERED_DEVICE = {"UAuth": True, "Status": -1, "RC": 34, "FailProcess": 5}


@pytest.mark.parametrize(
    ("c305_gen", "c661_do", "error_type", "message_part"),
    [
        # Issue #7: an enrollment reply the scraper does not know is not a wrong password.
        (
            _UNREGISTERED_DEVICE,
            {"ScreenId": 7, "Gen": {"RC": 2, "Msg": "Please update the app"}},
            "GENERAL_ERROR",
            "Please update the app",
        ),
        (_UNREGISTERED_DEVICE, {}, "GENERAL_ERROR", "ScreenId=None"),
        # Real credential rejections still report INVALID_CREDENTIALS.
        (
            {"UAuth": False, "Status": -1, "RC": 11, "Msg": "פרטים שגויים"},
            {},
            "INVALID_CREDENTIALS",
            "פרטים שגויים",
        ),
        (
            _UNREGISTERED_DEVICE,
            {"Gen": {"RC": 11, "Msg": "שם המשתמש או הסיסמה אינם נכונים"}},
            "INVALID_CREDENTIALS",
            "אינם נכונים",
        ),
    ],
)
@pytest.mark.asyncio
async def test_max_login_failure_classification(
    c305_gen: dict, c661_do: dict, error_type: str, message_part: str
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_login_handler(c305_gen, c661_do))
    ) as client:
        scraper = create_scraper("max", {"username": "u", "password": "p"}, client=client)
        res = await scraper.scrape()

    assert res.success is False
    assert res.error_type == error_type
    assert message_part in (res.error_message or "")


@pytest.mark.asyncio
async def test_max_debug_log_shows_codes_not_credentials(caplog) -> None:
    gen = {"UAuth": True, "Status": -1, "RC": 11, "FailProcess": 3, "Msg": "message"}
    async with httpx.AsyncClient(transport=httpx.MockTransport(_login_handler(gen, {}))) as client:
        scraper = create_scraper(
            "max", {"username": "me@example.com", "password": "s3cret!"}, client=client
        )
        with caplog.at_level("DEBUG", logger="israeli_finance_scrapers.providers.cards.max"):
            res = await scraper.scrape()

    assert res.error_type == "INVALID_CREDENTIALS"
    # The error itself names the step and Max's codes, even with logging off.
    assert res.error_message == "message (C305 RC=11, FailProcess=3)"
    assert "Max C305:" in caplog.text and "'RC': 11" in caplog.text
    assert "me@example.com" not in caplog.text and "s3cret!" not in caplog.text
