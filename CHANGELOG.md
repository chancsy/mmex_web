# Changelog

All notable changes to mmex_web, newest first. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versions: `MAJOR.MINOR.PATCH`. Versions start at 0.8.0; earlier entries are dated by when they were merged.

## [Unreleased]

## [0.9.0] - 2026-12-25

### Added

- **Search** across every account (the magnifying glass in the top bar): one box for payee, category, notes, `#tag` or amount, with money in and out totalled. ([#8](../../pull/8))
- Search filters for dates, account, type, status, category, payee, notes, tags and an amount range. Payee and Notes take `*` and `?` wildcards. ([#8](../../pull/8))
- Tapping an amount in the By category report opens Search on the entries behind it. ([#8](../../pull/8))
- An account's page can add or remove MMEX's favourite star. It asks first, since it changes the MMEX file, and History can undo it. ([#9](../../pull/9))
- `{YYYY}` and `{MM}` in a recurring transaction's notes fill in from the payment date when it's entered, with a preview while you type them. ([#10](../../pull/10))

### Verified

- The test suite (252 tests), including the schema checks against a copy of a real database.
- At phone width in Chromium: search, its filters, the report figures, the star and the recurring notes, on a copy of a real database.
- Not yet verified: a star changed here, opened in desktop or Android MMEX.

## [0.8.0] - 2026-12-25

### Added

- **Recurring** page for MMEX's scheduled transactions: a list with due dates and a count on the menu; add, edit and delete; **Enter** or **Skip** the next occurrence, stepping dates as MMEX does. Nothing is added by itself, and schedules with split categories, attachments or custom fields are left to desktop MMEX. ([#6](../../pull/6))
- Amount boxes take sums as MMEX's do (`12.50+3*2`), with keys for the operators, brackets and `=` for phone keypads. ([#5](../../pull/5))

## 2026-11-25

### Added

- The Accounts page shows **Assets** and **Balance**, as MMEX's home page does. ([#4](../../pull/4))

### Changed

- The Accounts page leaves out future-dated transactions by default, with a setting to include them. ([#4](../../pull/4))

## 2026-11-19

### Added

- **Duplicate** a transaction from its edit page. ([#3](../../pull/3))

## 2026-11-17

### Added

- **Reports:** month-end balances, net worth, income vs expenses, by category, and account changes by month or year, plus `GET /api/reports/month-end` for programs. Asset accounts are valued as MMEX values them. ([#1](../../pull/1))
- Net worth by year, and charts on the report pages. ([#2](../../pull/2))
- Report settings: your own Net worth chart lines, a start year for the All range, and accounts and categories to leave out of income vs expenses. ([#2](../../pull/2))

### Changed

- The Settings page is grouped into folding sections with one Save button. ([#2](../../pull/2))

## 2026-11-14

First public release.

### Added

- Accounts and account registers, with one-tap reconciliation flags.
- Entry, edit and delete of transactions, including transfers and twin entries, with undo from History.
- Currency rates.
- An approval queue, with a JSON API through which other programs propose entries.
- A write engine with backups and a journal, also usable from the command line.
