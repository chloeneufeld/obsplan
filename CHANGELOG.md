# Changelog

## 0.10.0

First public release.

- **Target page reorganized.** The left panel holds the target: pointings first, then setup and exposures, then one
  visibility strip per night. The image toolbar is a single row; layers and stretch are under **View**, mouse and
  keyboard help under **?**. The right panel appears only for a selected pointing and holds everything about it:
  position, angle, sky pointings, its own setup, starlist line, duplicate, mosaic and delete.
- **Tonight** shows twilight times and, for the next block, the airmass now and at its end, any problem with starting
  it now, and its starlist line and finding chart.
- **Red night mode** switches on and off from the top bar.
- One stylesheet with one look for tabs, panels, popovers and the observing-log sheet; the saving indicator is in
  the top bar on every page.
- Shorter on-page text throughout; the app says "setup" everywhere.
- **Browser only.** `obsplan serve` is the one command; the other commands, the notebook and the notebook-facing
  Python functions are gone. Moving the data folder and going back to a snapshot are described in Settings.
- Removed: automatic scheduling, the per-frame log with FITS-header ingest, and code with no page behind it
  (readiness checklist, replanning, per-target image upload, next-block ranking, redirects from pages that no longer
  exist). `scipy` is no longer required. The database layout is unchanged.
- `scripts/check_private.py` replaces the release-zip script: it checks every file git would publish.

Earlier versions were not published.
