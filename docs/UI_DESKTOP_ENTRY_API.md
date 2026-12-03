# Desktop entry API for the UI team

The desktop window does not need a new API. These routes are what the voucher grid, the day book, and the ledger footer call. Amounts stay JSON numbers. Build them from paise and send `Number((paise / 100).toFixed(2))`. The API does not accept a decimal-string contract.

All paths are under `/api/v1`. A successful body still includes `request_id`.

## Day book

`GET /erp/vouchers`

Existing clients that only read `items` keep working. New fields are added beside `items`.

Query:

| Name | Meaning |
|---|---|
| `voucher_type` | Optional. One of `sales`, `purchase`, `payment`, `receipt`, `contra`, `journal`, `debit_note`, `credit_note` |
| `status` | Optional |
| `date_from`, `date_to` | Optional `YYYY-MM-DD`. Both inclusive. `date_from` after `date_to` is 400 |
| `q` | Optional. Matches voucher number, voucher narration, or a line narration |
| `limit` | Default 100, maximum 500 |
| `offset` | Default 0 |

Response:

```json
{
  "items": [
    {
      "id": "…",
      "voucher_number": "PAY-0042",
      "voucher_type": "payment",
      "voucher_date": "2026-12-01",
      "status": "posted",
      "total_amount": 124500.0,
      "narration": "Inv 1042 Nov",
      "journal_id": "…",
      "reference_type": null,
      "reference_id": null,
      "source_module": "vouchers",
      "created_at": "…"
    }
  ],
  "total": 240,
  "debit_total": 980000.0,
  "credit_total": 980000.0
}
```

`total`, `debit_total`, and `credit_total` describe the filtered set, not the current page. `debit_total` and `credit_total` are the sum of voucher lines. `items[].total_amount` is the voucher header amount for the amount column. `narration` is the Particulars text when the row has no party name.

A projected voucher has a non-empty `reference_type`:

| `reference_type` | Source screen |
|---|---|
| `ap_invoice` | AP invoice |
| `ap_payment` | AP payment |
| `ar_invoice` | AR invoice |
| `ar_receipt` | AR receipt, including the banking receipt screen |
| `banking_transfer` | Banking internal transfer |

An empty `reference_type` is a voucher typed on the voucher screen. Detail (`GET /erp/vouchers/{id}`) still returns `metadata.projected` and the lines. The list does not.

Show More while `offset + items.length < total`.

## Edit a draft in place

`PUT /erp/vouchers/{voucher_id}`

Allowed only when status is `draft` or `validated`. A `validated` voucher returns to `draft` after a successful edit, so it must be validated again. Posted, approved, cancelled, reversed, and projected vouchers return 400.

Send only the fields that change. `narration: null` clears the narration. Omitting `lines` leaves the lines as they are. `lines` replaces every line. Each line needs `account_id` and exactly one of `debit_amount` or `credit_amount`. Amounts are numbers, not strings. The server does not add the bank or party line for you. Send the full grid.

```json
{
  "voucher_date": "2026-12-01",
  "narration": "Rent",
  "lines": [
    {"account_id": "…", "debit_amount": 0, "credit_amount": 25000, "narration": null, "party_type": null, "party_id": null},
    {"account_id": "…", "debit_amount": 25000, "credit_amount": 0, "narration": "December", "party_type": "vendor", "party_id": "…"}
  ]
}
```

Response `item` is the same shape as `GET /erp/vouchers/{id}`: `{ "voucher": {…}, "lines": […] }`.

The voucher number does not change. Keep the same idempotency key on create. This update does not create a second voucher.

## Ledger balance in the footer

`GET /erp/gl/accounts/{account_id}/balance?as_of=YYYY-MM-DD`

This is the posted ledger up to and including that date. It is not the period list, and it is not capped at 200 rows. A missing ledger is 404.

```json
{
  "item": {
    "account_id": "…",
    "account_code": "1010",
    "account_name": "HDFC Current",
    "as_of": "2026-12-01",
    "debit_total": 1000.0,
    "credit_total": 452300.0,
    "closing_balance": 451300.0,
    "balance_side": "Cr",
    "nature": "debit"
  }
}
```

Show `closing_balance` with `balance_side` (`Dr` or `Cr`). The sign matches posting: a debit-nature ledger closes at debits minus credits, and a credit-nature ledger closes at credits minus debits. A negative natural balance flips the side. Call this when the user leaves the ledger cell, not on each keystroke.

`GET /erp/gl/balances?fiscal_period_id=` is unchanged and still returns at most 200 period rows.

## Suggestions on the voucher grid

`POST /erp/vouchers/suggest`

This reads this organisation's own voucher lines. It does not call a model, and it never posts. Send a party, a narration, or both. With neither, `suggestions` is empty.

```json
{
  "voucher_type": "payment",
  "narration": "rent",
  "party_type": "vendor",
  "party_id": "…"
}
```

```json
{
  "suggestions": [
    {
      "account_id": "…",
      "account_code": "5000",
      "account_name": "Rent",
      "confidence": 0.8,
      "reason": "Used on 4 of the last 5 matching voucher lines",
      "evidence": [
        {
          "voucher_id": "…",
          "voucher_number": "PAY-0041",
          "voucher_date": "2026-11-28",
          "narration": "rent",
          "debit_amount": 98000.0,
          "credit_amount": 0.0
        }
      ]
    }
  ]
}
```

`confidence` is from 0 to 1. Fewer than three matching lines is capped at 0.6, so it must not be prefilled. At 0.85 or above, prefill only. Accept fills the cell. Reject and Explain do not submit. There is still no suggestion endpoint that posts a voucher.

Invoice-document suggestions are unchanged: `POST /finance-os/invoice-ai/predict` and `GET /finance-os/invoice-ai/suggestions?extraction_id=`.

## What did not change

- Create stays `POST /erp/vouchers` and the typed routes `POST /erp/vouchers/{sales|purchase|payment|receipt|contra|journal}`.
- Validate, submit, approve, generate journal, post, cancel, and reverse are the same paths.
- `GET /permissions/evaluate` still answers one action (`allowed`, `reason`, `checks`). Call it per action and show the first allowed step. It does not return the next step by itself.
- Vendor bills stay on `POST /ap/invoices`. Customer bills stay on the AR invoice route. Issuing an AR invoice writes a projected sales voucher with `reference_type` `ar_invoice`. The S key opens the AR invoice form. The U key opens the AP invoice form. A direct purchase or sales voucher is only for an entry with no vendor or customer subledger.
- Credit and debit notes stay `POST /ap/invoices/{id}/credit-note`, `POST /ap/invoices/{id}/debit-note`, and the AR pair.
- Bill allocation stays on `POST /ap/payments` as `invoice_allocations`. The voucher create body still has no allocations.
- Parties stay `GET /ap/vendors` and `GET /ar/customers`. A line still posts to `account_id`. `party_type` and `party_id` are optional on the line.
- Period and lock stay `GET /erp/ledger/periods`. Pick the row whose `start_date` and `end_date` contain the voucher date, and read `lock_status` (`open`, `soft_locked`, `hard_locked`).
