# ledger-norm

Turn messy bank CSV exports into a clean, categorized, double-entry ledger, entirely on your own computer. Use the desktop app or the command line.

- **Exact money.** Amounts are parsed with `Decimal` and stored as integer minor units (cents, paisa). Floats are never used.
- **Private.** No network requests, telemetry, accounts or API keys.
- **Safe re-imports.** SHA-256 fingerprints keep overlapping statements from duplicating transactions.
- **Predictable rules.** The same rules and data always give the same categories, and every change is logged.
- **Nothing hidden.** Unmatched transactions go to a review queue, and original rows are kept.
- **Any bank.** A small JSON profile describes each bank's CSV layout. No code is needed.

> **Not tax, legal, or accounting advice.** This software organizes and adds up the data you give it, and its output may contain mistakes. Check important figures and consult a qualified professional before relying on them.

## Download for Windows

Programs for Windows 10 and 11 are published on the [Releases page](https://github.com/Mfr-dev08/ledger-norm/releases). If no release is listed yet, [run from source](#quickstart-from-source) or [build the program](#build-the-windows-program).

It is one file and needs no installation.

Windows may show "Windows protected your PC", because the program is new and unsigned. First compare the file's checksum with the one in the release notes:

```powershell
Get-FileHash .\ledger-norm-v0.1.0-windows-x64.exe
```

If they match and you want to continue, select **More info**, then **Run anyway**. You do not need to turn off SmartScreen or your antivirus.

## Quickstart from source

Requires Python 3.11 or newer with tkinter. Run these in the repository folder.

**Windows (PowerShell)**

```powershell
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python ledger_norm_gui.py
```

**macOS or Linux**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python ledger_norm_gui.py
```

The Windows installer from python.org includes tkinter unless "tcl/tk and IDLE" was turned off. Some Linux distributions package it separately. In the commands below, `python` means the one in `.venv`. The tool itself uses only the standard library. `requirements.txt` installs pytest for the tests.

## Desktop app

1. Select **Try the sample** to see a bundled statement, then **Import and categorize**.
2. For your own bank, select **Save editable examples...** and edit the copied profile and rules. See [Add your bank](#add-your-bank) and [Rules](#rules).
3. Choose your bank CSV and select **Preview**. Nothing is saved yet. Check that dates and signs are right: money out should be negative.
4. Select **Import and categorize**, then **Export...** for a CSV or JSON journal.

Your ledger is saved in a `LedgerNorm` folder in your user folder unless you choose another place. The sample uses its own ledger, so it never mixes with yours.

## Command line

```bash
python -m ledger_norm init
python -m ledger_norm import samples/sample_statement.csv --profile profiles/example_bank.json
python -m ledger_norm rules-apply --rules profiles/example_rules.json
python -m ledger_norm review
python -m ledger_norm export --output journal.csv
```

Add `--help` after any command to see its options.

If any row is invalid, `import` rejects the whole file and lists the problems. With `--skip-invalid`, valid rows are imported and invalid ones are logged in the database.

## Add your bank

No code is needed. Copy `profiles/example_bank.json`, edit it, and preview the result without saving anything:

```bash
python -m ledger_norm import my_statement.csv --profile profiles/my_bank.json --dry-run
```

| Key | Required | Meaning |
| --- | --- | --- |
| `name` | yes | Label stored with each import |
| `account` | yes | Ledger account for this bank account, such as `Assets:Bank:Current` |
| `currency` | yes | Currency code, such as `USD` or `PKR` |
| `date_format` | yes | Python `strptime` format, such as `%d/%m/%Y` |
| `columns` | yes | Column mapping, described below |
| `minor_units` | no | Decimal places in the currency, 0 to 4 (default 2) |
| `encoding` | no | Default `utf-8`, which also accepts a BOM |
| `delimiter` | no | Default `,` |
| `skip_rows` | no | Lines above the header |
| `skip_footer_rows` | no | Non-blank rows to ignore at the end |
| `decimal_separator` | no | Default `.` |
| `thousands_separator` | no | Default `,`. Use `""` for none |
| `currency_symbols` | no | Text to strip from amounts, such as `["Rs.", "$"]` |
| `invert_sign` | no | `true` if positive means money out, as on many card statements |
| `absolute_debit_credit` | no | `true` if the bank writes debits as negative numbers in the debit column |

`columns` needs `date`, `description` (one name, or a list of names to join) and **either** `amount` **or** both `debit` and `credit`. `merchant` is optional. For a bank with one signed column:

```json
{
  "name": "Signed amount example",
  "account": "Assets:Bank:Savings",
  "currency": "USD",
  "date_format": "%Y-%m-%d",
  "columns": {
    "date": "Date",
    "description": ["Payee", "Memo"],
    "amount": "Amount"
  }
}
```

Misspelled keys are reported as errors. If you contribute a profile, include only invented sample data.

## Rules

```json
{
  "id": "groceries",
  "priority": 60,
  "match": { "type": "contains", "field": "merchant", "value": "fresh basket" },
  "direction": "out",
  "set": { "category": "Groceries", "account": "Expenses:Groceries", "tags": ["household"] }
}
```

- The **lowest** `priority` number is tried first. Ties keep file order. The first match wins.
- `type` is `contains` or `regex`. Both ignore case.
- `field` is `description` (default) or `merchant`.
- `direction` is `any` (default), `in` or `out`.

For transfers between your own accounts, send both sides to one clearing account, as the example rules do with `Assets:Clearing:Transfers`. It returns to zero once both statements are imported, so the transfer is not counted twice.

## How duplicates are detected

Each transaction gets a SHA-256 fingerprint of its date, amount, normalized description and occurrence index. Fingerprints are unique per bank account and currency. The occurrence index numbers identical rows within one file, so two identical coffees on one day are both kept, and re-importing them adds nothing.

Limits to know about:

- If a bank lists one purchase twice by mistake, both rows are kept. `import` prints a note when a file has identical rows.
- If one statement ends partway through a day and the next begins later that same day, identical purchases split between them look like one. Export whole days to avoid this.
- If a bank changes a description, for example from pending to posted, the row counts as new. Import posted transactions only.
- Changing a profile's `description` columns or `account` changes the identity of later imports.

## Export format

CSV has one line per posting and two postings per transaction. JSON has one object per transaction, with amounts as strings and as integer minor units (positive is a debit, negative is a credit). Export stops if any entry does not balance. Uncategorized transactions are posted to `Suspense:Uncategorized`.

CSV descriptions that begin with `=`, `+`, `-` or `@` get a leading `'`, because spreadsheets could run them as formulas. Use `--no-formula-escape` for unmodified text.

## Privacy

- Your statements, ledger and exports stay in the files you choose.
- The database is **not encrypted**. It contains your original statement rows, so use disk encryption and take care with backups. On Linux and macOS it is created readable only by you.
- `.gitignore` excludes databases, `statements/`, `exports/`, and CSV or JSON files in the repository root. Check what you commit.

## Build the Windows program

On Windows 10 or 11, with Python 3.11 or newer:

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

The script creates its own environment, runs the tests, builds with PyInstaller and runs the program's self-test. It writes the `.exe` and `SHA256SUMS.txt` to `dist\`. Attach both to a GitHub release instead of committing them.

The program contains Python, Tcl/Tk and other open source packages. If you distribute it, include the license notices that those projects require.

## Repository layout

```text
ledger_norm_gui.py     desktop app
gui_common.py          bundled-file lookup and shared window code
ledger_norm/cli.py     command line
ledger_norm/parser.py  bank profiles and CSV parsing
ledger_norm/money.py   exact amounts
ledger_norm/dedupe.py  fingerprints
ledger_norm/rules.py   categorization rules
ledger_norm/db.py      SQLite schema and storage
ledger_norm/importer.py, export.py, service.py   import, export, and shared workflow
profiles/ samples/     example bank profile, rules and an invented statement
build_exe.ps1          Windows build
tests/                 run with: python -m pytest
```

## License

MIT. See `LICENSE`.
