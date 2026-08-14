# Orflax Stockflow

Production weigh-in and gate dispatch for Orflax.

See [SPEC.md](SPEC.md) for the product rules.

## Hardware (first station)

- Heavy-duty platform scale **150 kg**, **RS-232 PRINT** (RSA / industrial)
- FTDI USB–serial if the indicator is DB9
- **A4** printer (laser/inkjet) — slips and bills
- **1–2** USB 2D scanners **or** phones for gate QR (mobile app)
- Mini PC at the scale + UPS

No label printer. No per-unit barcodes.

## Software

PostgreSQL, web app, mobile app, local scale agent. Details in SPEC.md.
