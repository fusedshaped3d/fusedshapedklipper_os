# Fused app for Android (APK)

The APK is the same app as `app/index.html`, wrapped with Capacitor so it installs like any Android app.
GitHub builds it: **Actions → Build Android app → Run workflow** (or any push that changes `app/`).
The APK is attached to the release **app-latest** on the repository's Releases page.

- Debug-signed: Android asks to allow "install unknown apps" for your browser or file manager.
- Camera permission is asked the first time you scan a printer's QR code.
- Works over the internet through your relay, and on the same Wi-Fi through the printer's LAN port 7130.
- For the Play Store, build `bundleRelease` with your own upload key (kept as a GitHub secret).
