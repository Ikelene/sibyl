# Status-line emojis

One icon per thing Sibyl does, shown in front of its "show its work" status lines on Discord, Ember and Fluxer.
`sibyl_<kind>.svg` is the source, `sibyl_<kind>.png` the 128 px picture the bots upload (a `.` in a kind becomes `_`:
`computer.run` is `sibyl_computer_run`). `contact.png` shows them all, big and at chat size, on Discord's dark and light
backgrounds.

The SVGs are written by `build.py`, which holds every glyph: square tiles with square corners, brand colours (web tools
green, memory mint, talking sky, computer dark with light-green glyphs, done green, failed red), white glyphs with a
10/128 mitred stroke so they read at 20-24 px.

    python assets/emoji/build.py           # SVGs, PNGs and contact.png
    python assets/emoji/build.py --svg     # SVGs only

The PNGs are rendered with a headless Chromium browser: Edge on Windows, `chromium` or `google-chrome` elsewhere, or the
one in `SIBYL_BROWSER`. Nothing to pip install.

Changing a picture: the bots skip names that already exist, so delete the old emoji (Discord: the application's Emojis
page in the Developer Portal; Fluxer: the server's emoji settings) and restart the bot to upload the new one. On Ember,
replace it in the server and post it again.
