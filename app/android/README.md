# Fused app for Android (APK)

The APK is the same app as `app/index.html`, wrapped with Capacitor so it installs like any Android app.
GitHub builds it: **Actions → Build Android app → Run workflow** (or any push that changes `app/`).
The APK is attached to the release **app-latest** on the repository's Releases page.

- Debug-signed: Android asks to allow "install unknown apps" for your browser or file manager.
- Camera permission is asked the first time you scan a printer's QR code.
- Works over the internet through your relay, and on the same Wi-Fi through the printer's LAN port 7130.
- For the Play Store, build `bundleRelease` with your own upload key (kept as a GitHub secret).

## Notifications with the app closed (Firebase)

Do these yourself; never send the files to anyone.
1. Firebase console → your project → **Add app → Android**. Package name: `in.pheonixlogos3d.fused`. Download `google-services.json`.
2. GitHub → this repository → Settings → Secrets and variables → Actions → **New repository secret**:
   name `GOOGLE_SERVICES_JSON`, value: the whole content of `google-services.json`.
3. Firebase → Project settings → Service accounts → **Generate new private key**. On your PC, in `relay/cloudflare`:
   `npx wrangler secret put FCM_SERVICE_ACCOUNT` and paste the whole JSON. Then `npx wrangler deploy`.
4. Actions → Build Android app → Run workflow. Install the new APK and allow notifications.
The Controls tab then says *Arrive with the app closed*.
