# Changelog

## 0.11.1

- **Large FITS images.** There is no size limit any more. **+ FITS** can link a file where it is (paste its path; nothing is copied) or copy one into your data folder. Only the part of the image in view is read, so a file of several GB opens as fast as a small one. Cubes show the median of a sample of planes.
- **Your own images keep their resolution.** A linked or copied image is drawn with its own pixel size over the chosen field of view, not the survey's sampling, so zooming in shows its full detail; blinking keeps the view on the same sky. Fields wider than 4096 of the image's pixels are drawn at 4096 pixels across, and the image label says so.
- **Red exposure suggestions.** In an exposure preset, "match blue" under a red length gives the length that makes the red exposures end with the blue ones, for the number of red exposures entered; click it to use it.
- Fixed: "disk I/O error" when the data folder is in OneDrive, Dropbox or iCloud. The database no longer uses a write-ahead log, which does not work in synced folders; existing databases are switched when opened. If a change cannot be saved, the page now says so.
- `scripts/check_private.py` explains what to do when files listed in `.gitignore` are already in git.

## 0.11.0

- **Step-by-step exposure presets.** A preset can list every stop at a pointing in order (for example Sky 1, Very short, Short, Medium, Deep 1, Sky 2, ...), each with its own blue and red exposures. The time of each step and the total are shown; the steps appear on the target's page, on Tonight and in the printed plan, and "Fill from plan" writes them into the observing log.
- A science step can carry a dither (east and north, or along and across the slices). Tonight shows it converted to east and north for the pointing's angle.
- Presets have an allowance per step (or per block) for saturation checks, guider settling and other small delays, and notes that show on Tonight and in the printed plan.
- **Your own FITS images** on a target's page: add an image with a sky WCS from the image menu, and switch between it and the survey image with **Blink** or the B key while the pointings stay in place.
- **Import DS9 regions** on a target's page: boxes and 4-corner polygons in fk5 become pointings (circles and points give a center only), with a preview on the image and a choice of setup for all of them.
- A pointing's panel lists where it is scheduled, with a link to that block; scheduled pointings show the night in the list.
- Fixed: a pointing that was only waiting in "To schedule" could not be deleted. Deleting one that is on a night now says where and removes its blocks after you confirm.
- Targets: clicking a curve on the visibility plot highlights the target in the list; clicking its name opens it.
- Legacy DR11, DR10 and DR9 can be chosen for the image.
- The flux-standard warning names the setup and shows only on nights that use it.
- Red night mode and `--no-browser` are removed.

## 0.10.0

First public release.

- **Target page reorganized.** The left panel holds the target: pointings first, then setup and exposures, then one
  visibility strip per night. The image toolbar is a single row; layers and stretch are under **View**, mouse and
  keyboard help under **?**. The right panel appears only for a selected pointing and holds everything about it:
  position, angle, sky pointings, its own setup, starlist line, duplicate, mosaic and delete.
- **Tonight** shows twilight times and, for the next block, the airmass now and at its end, any problem with starting
  it now, and its starlist line and finding chart.
- One stylesheet with one look for tabs, panels, popovers and the observing-log sheet; the saving indicator is in
  the top bar on every page.
- Shorter on-page text throughout; the app says "setup" everywhere.
- **Browser only.** `obsplan serve` is the one command (options: `--offline`, `--port`, `--data`)
