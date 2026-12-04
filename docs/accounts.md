# FusedCloud accounts (optional)

Signing in adds your **name, username and photo** to the phone. Every printer the phone is paired with shows them in **Fused OS → Connect phone**, together with the login email. Printers stay paired per phone: their keys are never stored in the account.

Sign-in is **required** in the app. Methods: **Google** and **email + password** (register with first name, last name, username, email and the password typed twice; no email code). GitHub sign-in is in the code, but its button is hidden until it's set up. Users can change their name, username and photo, reset a forgotten password (Firebase emails the reset link), sign out, and delete the account.

Everything runs on the Firebase project you already use for notifications, on the free plan (Spark).

## One-time setup

The app build already uses your Firebase project from the `GOOGLE_SERVICES_JSON` secret (the one for notifications), so there is **no extra web config to add**. You only switch the sign-in methods on and give the relay an email sender. Don't paste any keys into a chat.

### A. Firebase console (https://console.firebase.google.com → your project)
1. **Build → Authentication → Get started.**
2. **Sign-in method → Email/Password → Enable** (only the first switch) → Save.
3. **Sign-in method → Add new provider → Google → Enable.** Choose a support email → Save.
4. *(Optional, skip for now)* **Sign-in method → Add new provider → GitHub → Enable.** Firebase shows a **callback URL**: copy it.
   * In a new tab, go to github.com → your photo → **Settings → Developer settings → OAuth Apps → New OAuth App**:
     Name `FusedCloud`, Homepage `https://pheonixlogos3d.in`, Authorization callback URL: paste the Firebase callback URL → Register.
   * Copy the **Client ID**, click **Generate a new client secret** and copy it.
   * Paste both into the Firebase GitHub dialog → Save.
5. **Build → Firestore Database → Create database** → Production mode → a location near you (for example `asia-south1`, Mumbai) → Create.
   Open the **Rules** tab, replace everything with the contents of `firestore.rules` from this repository → **Publish**.
6. **Project settings (gear) → General → Your apps → the Android app** `in.pheonixlogos3d.fused` → **Add fingerprint**: paste your signing key's **SHA-1**. Google sign-in on Android needs it. Get it on your PC from the keystore you made for `ANDROID_KEYSTORE_B64`:
   ```
   keytool -list -v -keystore fused-release.p12 -storetype pkcs12 -alias fused
   ```
   Copy the `SHA1:` value → Save. Then **download google-services.json again** (same page) and paste its contents into the GitHub secret `GOOGLE_SERVICES_JSON` (replace the old value).

### B. Email + password
7. Nothing extra: the **Email/Password** provider from step 2 is enough. Optional: deploy the relay (`cd relay\cloudflare` then `npx wrangler deploy`). It already has `FCM_SERVICE_ACCOUNT` from the notification setup, and with it the app can tell a new email apart from a wrong password, sending new users straight to Register.

### C. Build the app
8. GitHub → **Actions → Build Android app → Run workflow** (or merge the pull request). When it's green, open FusedCloud → **Check for app update** → **Update now**.

Optional: to use the browser version of the app with accounts, also add the web config as `FIREBASE_WEB_CONFIG` (GitHub secret and `npx wrangler secret put FIREBASE_WEB_CONFIG`). Get it from Project settings → Your apps → **Add app → Web**.

## How it works

* The app loads the Firebase sign-in code only when you open **Account** (the round avatar at the top right), so it doesn't slow down startup.
* On Android, Google and GitHub sign-in use the system's own sign-in screens through the `@capacitor-firebase/authentication` plugin; the browser version uses a pop-up.
* Profiles are stored in Firestore `users/{uid}` as `{ name, username, photo }`. The photo is a 256 px JPEG of about 20 KB. Usernames are reserved in `usernames/{name}` as `{ uid }`, which keeps them unique without exposing emails. The rules in `firestore.rules` let each person read and change only their own profile.
* When the phone connects to a printer, it sends its profile over the encrypted link (`whoami`). The printer keeps the name, username and email with that phone's pairing and saves the photo as `config/fused/phones/<id>.jpg`. Removing the phone deletes them.
* **Email flow.** Register checks the username is free, creates the Firebase account with the password, and saves the profile (first/last name, username) in Firestore. Sign in checks the email and password with Firebase. A new email on Sign in is sent to Register; an existing email on Register is sent to Sign in.
* Until the sign-in settings are in the app, it shows "Sign-in is being set up" and cannot reach printers; Fused OS in the browser keeps working.
