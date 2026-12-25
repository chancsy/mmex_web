# Changelog

What changed in mmex_web, newest first. Version numbers start at 0.8.0;
earlier entries are dated by when they were merged.

## 0.8.0 - 2026-12-25

### Added
- **Recurring** page for MMEX's scheduled transactions: a list with due dates
  and a count on the menu; add, edit and delete; **Enter** or **Skip** the
  next occurrence, stepping dates as MMEX does. Nothing is added by itself,
  and schedules with split categories, attachments or custom fields are left
  to desktop MMEX. ([#6](../../pull/6))
- Amount boxes take sums as MMEX's do (`12.50+3*2`), with keys for the
  operators, brackets and `=` for phone keypads.
  ([#5](../../pull/5))

## 2026-11-25

### Added
- The Accounts page shows **Assets** and **Balance**, as MMEX's home page
  does. ([#4](../../pull/4))

### Changed
- The Accounts page leaves out future-dated transactions by default, with a
  setting to include them. ([#4](../../pull/4))

## 2026-11-19

### Added
- **Duplicate** a transaction from its edit page.
  ([#3](../../pull/3))

## 2026-11-17

### Added
- **Reports:** month-end balances, net worth, income vs expenses, by
  category, and account changes by month or year, plus
  `GET /api/reports/month-end` for programs. Asset accounts are valued as
  MMEX values them. ([#1](../../pull/1))
- Net worth by year, and charts on the report pages.
  ([#2](../../pull/2))
- Report settings: your own Net worth chart lines, a start year for the All
  range, and accounts and categories to leave out of income vs expenses.
  ([#2](../../pull/2))

### Changed
- The Settings page is grouped into folding sections with one Save button.
  ([#2](../../pull/2))

## 2026-11-14

First public release.

### Added
- Accounts and account registers, with one-tap reconciliation flags.
- Entry, edit and delete of transactions, including transfers and twin
  entries, with undo from History.
- Currency rates.
- An approval queue, with a JSON API through which other programs propose
  entries.
- A write engine with backups and a journal, also usable from the command
  line.
