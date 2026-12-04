# FusedCloud accounts (optional)

FusedCloud works without an account. Signing in adds your **name, username and photo** to the phone. Every printer the phone is paired with shows them in **Fused OS → Connect phone**, together with the login email. Printers stay paired per phone: their keys are never stored in the account.

Sign-in methods: **Google**, **GitHub**, and **username + email + password**. A password account is confirmed with a verification link sent to the email. Users can change their name, username and photo, reset a forgotten password, sign out, and delete the account.

Everything runs on the Firebase project you already use for notifications, on the free plan (Spark).

## One-time setup (about 15 minutes)

Do these in the **Firebase console** for your project. Don't paste any of these values into a chat: they go only into GitHub secrets, Cloudflare or your own terminal.

1. **Authentication → Get started → Sign-in method**
   * Enable **Email/Password**.
   * Enable **Google**.
   * Enable **GitHub**. You need a GitHub OAuth app:
     1. On GitHub, open Settings → Developer settings → OAuth Apps → New.
     2. Homepage: your relay address.
     3. Authorization callback URL: copy it from the Firebase GitHub dialog.
     4. Paste the GitHub **Client ID** and **Client secret** back into Firebase.
2. **Authentication → Settings → Authorized domains**: add your relay domain (for example `fused-relay.pheonixlogos3d.workers.dev`) so sign-in works in the browser version too.
3. **Firestore Database → Create database** (production mode, any region near you). Then go to **Rules**, paste the contents of `firestore.rules` from this repository and **Publish**.
4. **Project settings → Your apps → Android app** (`in.pheonixlogos3d.fused`): **Add fingerprint** with the **SHA-1** of your app signing key. Google sign-in needs it. On your PC, in the folder with your keystore:
   ```
   keytool -list -v -keystore fused-release.p12 -storetype pkcs12 -alias fused
   ```
   Copy the `SHA1:` line into Firebase. Then download **google-services.json** again and update the `GOOGLE_SERVICES_JSON` GitHub secret with the new file.
5. **Project settings → Your apps → Add app → Web** (name it "FusedCloud web"). Firebase shows a `firebaseConfig = { apiKey: ..., authDomain: ..., projectId: ..., ... }` block. Copy only the `{ ... }` part, written as JSON (double quotes around the keys).
6. Put that JSON in two places:
   * **GitHub**: open repository Settings → Secrets and variables → Actions, add a **new secret** `FIREBASE_WEB_CONFIG` and paste the JSON. The next app build turns accounts on.
   * **Cloudflare relay** (so the browser version has accounts too): in PowerShell, in `relay\cloudflare`, run
     ```
     npx wrangler secret put FIREBASE_WEB_CONFIG
     ```
     Paste the JSON, then run `npx wrangler deploy`.

## How it works

* The app loads the Firebase sign-in code only when you open **Account** (the round avatar at the top right), so it doesn't slow down startup.
* On Android, Google and GitHub sign-in use the system's own sign-in screens through the `@capacitor-firebase/authentication` plugin; the browser version uses a pop-up.
* Profiles are stored in Firestore `users/{uid}` as `{ name, username, photo }`. The photo is a 256 px JPEG of about 20 KB. Usernames are reserved in `usernames/{name}` as `{ uid }`, which keeps them unique without exposing emails. The rules in `firestore.rules` let each person read and change only their own profile.
* When the phone connects to a printer, it sends its profile over the encrypted link (`whoami`). The printer keeps the name, username and email with that phone's pairing and saves the photo as `config/fused/phones/<id>.jpg`. Removing the phone deletes them.
* If the account settings are missing, accounts stay off and nothing else changes.
