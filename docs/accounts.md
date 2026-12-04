# FusedCloud accounts (optional)

Signing in adds your **name, username and photo** to the phone. Every printer the phone is paired with shows them in **Fused OS → Connect phone**, together with the login email. Printers stay paired per phone: their keys are never stored in the account.

Sign-in is **required** in the app. Methods: **Google**, **GitHub**, and **username + email + password**. Registering and every email sign-in are confirmed with a **6-digit code** sent by email; your Cloudflare relay sends and checks the code. Users can change their name, username and photo, reset a forgotten password, sign out, and delete the account.

Everything runs on the Firebase project you already use for notifications, on the free plan (Spark).

## One-time setup

The app build already uses your Firebase project from the `GOOGLE_SERVICES_JSON` secret (the one for notifications), so there is **no extra web config to add**. You only switch the sign-in methods on and give the relay an email sender. Don't paste any keys into a chat.

### A. Firebase console (https://console.firebase.google.com → your project)
1. **Build → Authentication → Get started.**
2. **Sign-in method → Email/Password → Enable** (only the first switch) → Save.
3. **Sign-in method → Add new provider → Google → Enable.** Choose a support email → Save.
4. **Sign-in method → Add new provider → GitHub → Enable.** Firebase shows a **callback URL**: copy it.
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

### B. Email codes (Resend, free)
7. Sign up at https://resend.com → **Domains → Add Domain** → `pheonixlogos3d.in` → add the DNS records it shows at your domain provider → wait for **Verified**.
8. **API Keys → Create API Key** (Sending access) → copy it.
9. On your PC, in PowerShell:
   ```
   cd relay\cloudflare
   npx wrangler secret put RESEND_API_KEY
   npx wrangler secret put OTP_FROM
   npx wrangler deploy
   ```
   Paste the Resend key for the first. For the second, type `FusedCloud <login@pheonixlogos3d.in>`. The relay already has `FCM_SERVICE_ACCOUNT` from the notification setup; it uses it to create accounts and sign people in.

### C. Build the app
10. GitHub → **Actions → Build Android app → Run workflow** (or merge the pull request). When it's green, open FusedCloud → **Check for app update** → **Update now**.

Optional: to use the browser version of the app with accounts, also add the web config as `FIREBASE_WEB_CONFIG` (GitHub secret and `npx wrangler secret put FIREBASE_WEB_CONFIG`). Get it from Project settings → Your apps → **Add app → Web**.

## How it works

* The app loads the Firebase sign-in code only when you open **Account** (the round avatar at the top right), so it doesn't slow down startup.
* On Android, Google and GitHub sign-in use the system's own sign-in screens through the `@capacitor-firebase/authentication` plugin; the browser version uses a pop-up.
* Profiles are stored in Firestore `users/{uid}` as `{ name, username, photo }`. The photo is a 256 px JPEG of about 20 KB. Usernames are reserved in `usernames/{name}` as `{ uid }`, which keeps them unique without exposing emails. The rules in `firestore.rules` let each person read and change only their own profile.
* When the phone connects to a printer, it sends its profile over the encrypted link (`whoami`). The printer keeps the name, username and email with that phone's pairing and saves the photo as `config/fused/phones/<id>.jpg`. Removing the phone deletes them.
* **Email code flow.** To register, the app checks the username is free and the relay emails a code. When the code is right, the relay creates a verified Firebase account (with the password) and returns a one-time sign-in token. To sign in, Firebase checks the password on the phone, then the relay emails a code and signs the phone in after it's entered. Codes last 10 minutes, wrong codes get 5 tries, and there's one new code per 45 seconds and at most 6 an hour.
* Until the sign-in settings are in the app, it shows "Sign-in is being set up" and cannot reach printers; Fused OS in the browser keeps working.
