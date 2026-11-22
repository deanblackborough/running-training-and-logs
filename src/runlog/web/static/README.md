# Vendored front-end files

The app serves everything itself, with no CDN, so it works offline and never tells a third party
about your browsing.

| File | What | Source |
|---|---|---|
| `htmx.min.js` | htmx 2.0.11, the library that saves a form without reloading the page | `package/dist/htmx.min.js` from the npm package `htmx.org@2.0.11` (published by `carsongross`, repository `bigskysoftware/htmx`) |
| `htmx.LICENSE` | its licence (Zero-Clause BSD) | the same package |

The tarball was checked against the sha512 integrity hash that the npm registry lists for it
(`sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==`).
The extracted `htmx.min.js` has sha256
`d6fdc75f204e6bdefa99b69bf1e6d4ac69b8a364f77929f45c13476b4000f717`.

To upgrade, download the new tarball, check its integrity the same way, replace the file, and update
this note.

`app.css` is our own stylesheet.

`copy.js` and `export-choice.js` are our own small scripts for the Export page (the copy button, and
selecting a choice when you type in it), and `totals-layout.js` closes the months table on the main
page when the screen is narrow. They are plain files, so the page's security policy allows them
without any inline script. Each page works without them.
