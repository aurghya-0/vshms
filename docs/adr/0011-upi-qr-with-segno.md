# 0011: The UPI payment QR, drawn offline with segno

Date: 08-12-2026. Status: accepted.

## Context

The project owner wants a UPI payment QR on OPD bills, so a patient can pay what is still due
from any UPI app. Like everything at the counter it has to work with the internet off, and it
has to print sharp on laser, inkjet and 80 mm thermal printers.

## Decision

- An administrator sets the hospital's UPI ID and the name the payer sees in Settings → Modules
  (`upi_payee`, one row for the hospital, synced and audited as `admin.upi_changed`). No UPI ID,
  no QR.
- The QR holds a standard UPI payment link: `upi://pay?pa=<UPI ID>&pn=<name>&am=<amount due>
  &cu=INR&tn=Bill <number>`. It is printed on the A4 OPD bill and the 80 mm receipt only when an
  amount is still due and the bill is not cancelled (owner's choice: not on the bill screen and
  not on IPD bills for now).
- The QR is made by [segno](https://pypi.org/project/segno/) (owner approved the dependency,
  08-12-2026): pure Python, no dependencies of its own, BSD licence, ships wheels for every
  platform. The server turns segno's module grid into one SVG path of numbers; the template
  draws it, so no hand-built markup reaches the page and autoescaping stays on.
- The QR is 30 mm wide on paper, with medium error correction; the receipt grows by that much.
- Scanning only fills in the payer's app. The counter still records the payment against the bill
  as before; nothing checks with a bank.

## Checked

The printed QR on both the A4 bill and the receipt, rendered to PDF and read back with a QR
decoder, gives the same link with the right amount.

## Consequences

- One new runtime dependency (segno).
- A hospital that changes its UPI ID changes it once; every computer prints the new one after
  the next sync.
