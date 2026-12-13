# Changelog

## 0.12.0

- **The schedule is made of windows, one per target.** You choose which part of a night you want to be on which target; the app no longer schedules every pointing or works out block lengths from exposure times. Drag a window to move it and drag either edge to lengthen or shorten it (5 min steps; Shift for 1 min), or type its start, end or length. Times are kept to the minute.
- **All targets → Staged → on a night.** The Schedule page lists every science target with what its pointings need and when it is up. Stage the ones you are considering, then drag a staged target onto the timeline or use "+ night". Each target shows where it is scheduled; "+ window" gives it another window, for example on a second night.
- **Exposures are a reminder, not a schedule.** Setups and exposure presets stay on the pointings. They are listed in the window's panel, on Tonight and in the printed plan, and "Fill from plan" still writes them into the observing log, but they never change a window. If a target's windows add up to clearly less than its pointings would take with overheads, the window gets a warning; "Fit window" sets it to that estimate.
- **Setup changes are listed** between blocks, and between the pointings of one target, with the time to allow for each. They are shown in the order of the night, as ticks on the timeline and in the printed plan, and are no longer warnings.
- **The printed night plan summarizes each target**: its window, then every pointing with coordinates, angle, setup, planned exposures (step by step for such presets) and notes.
- **Export DS9 regions** on a target's page saves its pointings as a region file (fk5 polygons, sky pointings dashed yellow). "Import DS9 regions" reads the same file back.
- **Targets: delete selected.** Tick targets and delete them with their pointings in one go; the confirmation names any that are on the schedule.
- Existing plans are converted when a database is opened, after the usual backup in `backups/upgrades`: neighbouring blocks of one target become one window from the first start to the last end, and pointings that were only waiting become one staged target. Run archives from older versions are converted when imported. Each window then covers all of its target's pointings, so a target of which only some pointings were scheduled may now show a short-window warning.
- Deleting a pointing no longer touches the schedule (the window belongs to the target). Tonight's "Copy starlist lines" copies a line for each pointing of the target; each pointing also has its own button.
- The flux-standard dialog lets you choose the setup the standard is for.
- **FITS cubes.** A cube used as a target's image now gets a Planes row above the image: choose one plane and step through them, or a range combined as mean, sum, median or maximum. The plane axis is read from the header and shown with the plane numbers (velocities in km/s, wavelengths in Å). The choice is remembered per file. Only the planes asked for, and only the part of them in view, are read. Until you choose, the whole cube is shown (its median, as before).
- **Your own images are drawn in the browser.** The server sends the pixel values of the view once; scale, black and white levels and colors are then applied on the page, so the sliders answer as you drag them and nothing goes back to the server. New controls above the image: Black level, color tables (gray, inverted, heat, viridis, magma) and "lock levels", which keeps the black and white values fixed while you step through planes.
- Schedule: the selected block is drawn on top of its neighbours, so both of its edges can be grabbed where blocks overlap.
- **Printed night plan, simplified.** It opens with a picture of the night: the windows on a time axis and each target's airmass under them (thick while it is observed), with sunset, the 12° and 18° twilights and sunrise marked; the same times follow as a small table. The plan table gives every slot in full in the site's time, in UT and in a third zone (the one your computer is in, or pick another at the top of the page); the LST and # columns are gone. Notes and warnings have their own columns. Each target then has its name, window and notes with its finding chart beside them, kept in one piece across page breaks, followed by its pointings across the full width of the page (a table beside the chart ran under it, and the chart was cut in two, when a browser made the PDF). Explanatory text is removed; a pointing with the same step-by-step exposures as an earlier one says "same as" it.
- **Daylight, twilight and the Moon on the Schedule page.** The timeline now runs from sunset to sunrise and is shaded in steps like the printed plan (daylight strongest, then 6°, 12°, 18°, clear when dark); on the dark theme the shading is a lighter wash so it stands out. The hours the Moon is above the horizon are tinted (more for a fuller Moon) and marked with a bar, on the timeline, in the plot under it and in the printed plan's picture, which also says when it rises or sets.
- **Instrument setups on the printed plan.** A table of every setup used that night, in the order needed, with what is entered at the telescope: slicer, binning and, per arm, grating, central and peak wavelength, readout mode and the wavelengths covered.
- **A window can have its own setup and its own pointings.** For a pointing that needs two setups: select the target's window on the Schedule page, press "Another window for this target", and give the new window the other setup ("Setup for this window") and only the pointings it is for (untick the rest). Each kind of window is judged for length on its own; the setup change between them is listed; the observing log, Tonight and the printed plan show each window with its setup and pointings. Useful as well for splitting a target's pointings over two nights.
- Schedule: the selected window says "needs 1.4 hours (85 minutes) for 3 pointings"; the lists say "needs 1.4 h (85 min)".
- Starlists download as `.txt` (they were `.lst`).
- **Quick visibility: Vera C. Rubin Observatory** can be chosen as the site (15–86.5° elevation). Times on that page are then given in the chosen observatory's time.
- Fixed: notes typed for a block on the Schedule page were lost if you then clicked another block on the timeline or pressed Esc (noticed with standard stars; it affected every block, and labels too).
- Fixed: blinking between your image and the survey image moved the picture slightly, because the controls above it came and went. The bar now keeps its place.
- **Offset stars for faint targets.** On a target's page, "Offset star…" (or "Find an offset star…" on a pointing) lists the bright Gaia DR3 stars nearby with G magnitude, distance and the move from the star to the pointing, and circles them on the image; "Use" adds the star. You can also type a star's coordinates yourself, which works offline. The starlist then has a line at the star's position, straight after its pointing, with `raoffset` and `decoffset` (arcseconds, east and north positive: the move from the star to the pointing), the pointing's rotator angle, and a comment in the form Keck's examples use (`14.51" W, 16.99" S to name`). The offsets are worked out again whenever the star or its pointing is moved. Offset stars entered before this keep the offsets they had. The star list needs the network; it is kept in the cache afterwards.
- **Reminders on Tonight.** Three lists from the instrument definition: start of the night (OA starlist tab, loading your starlist, the configuration settings, the object-name option on the blue exposure GUI), at every target (change configuration, change PA, ask the OA to MARK BASE), and end of the night (disable the KCWI rotator, end-of-night shutdown, check everything closed). Start and end steps can be ticked and the ticks are kept with the night; the every-target list says what the next target needs ("Now: A → B", "Next: 45.0°"). The lists live in `instruments/kcwi/definition.yaml` under `night_checklist` and are marked as unverified notes from the telescope.
- **Guider view on the target image.** "Guider view: all three slicers" in the layers menu outlines the large, medium and small slicer on every pointing, as the KCWI guider display does. "Only the selected pointing" hides the others (its offset stars stay).
- **Download cutout (FITS)** on a target's page saves the survey cutout being shown, with its WCS, one plane per band.
- **Times together.** Wherever LST was shown alone it now comes with the telescope's time and UT, and your own zone if you chose one: the time cursor on the Schedule and Quick visibility pages, the clocks on Tonight, and a "Now" clock in the top bar of every page.
- **Sky view:** the Moon's track and position are drawn; the telescope's pointing limit is a filled red region and your airmass limit a grey wash, instead of dashed yellow lines that read as a standard star's track. On the airmass plot the limit line is red and dotted.
- **Printed plan:** notes written on a target's window are printed under the target's own notes. Standard stars get their own page: coordinates, window, magnitude, type, setup, notes, the starlist line and room to write.
- Observing log: the target type of a setup row filled from the plan is the name of the configuration.
- Fixed: notes for a target or a pointing were lost if you selected another one, or left the page, before the field lost focus. Notes on Tonight could be replaced by the page's refresh while you were typing. Every notes field now saves when you leave it, when the selection changes and when the page is left.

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
