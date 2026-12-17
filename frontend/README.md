# UpFeed frontend and Android app

The frontend is a React 19 and Vite app. The same built `dist/` is packaged
for Android with Capacitor 8.

## Environment

Set these Vite variables in your deployment environment or local ignored
`.env` file:

| Variable | Use |
| --- | --- |
| `VITE_API_URL` | HTTPS URL of the deployed Render backend. Never use localhost; local and non-Render URLs fall back to `https://upfeed.onrender.com`. |
| `VITE_SUPABASE_URL` | Supabase project URL for authentication. |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | Supabase publishable key (`VITE_SUPABASE_KEY` is supported as a legacy fallback). |
| `VITE_VAPID_PUBLIC_KEY` | Optional; browser Web Push only. Android uses FCM. |

Do not place service-account credentials or private keys in frontend variables.

## Website development

```sh
npm install
npm run dev
```

Run `npm run lint` and `npm run build` before shipping frontend changes.

## Android development

Capacitor has already been initialized with app ID `com.upendra.upfeed`,
`androidScheme: "https"`, and an existing Android project. Use Node 20+ and
Android Studio with its SDK installed.

1. Set `VITE_API_URL` to the production Render API URL before building.
2. In Firebase, register the Android package `com.upendra.upfeed`, enable
   Firebase Cloud Messaging, and put the Firebase client config at
   `android/app/google-services.json`. That file is ignored by Git.
3. Apply Supabase migration
   [`../backend/migrations/017_native_push_devices.sql`](../backend/migrations/017_native_push_devices.sql)
   after migrations 001–016. Configure backend secret `FCM_SERVICE_ACCOUNT_JSON`
   with the Firebase service-account JSON that can send FCM messages. Never
   commit that credential.
4. Allow `com.upendra.upfeed://login-callback` in Supabase Auth redirect URLs
   for native OAuth and email confirmation.
5. Build and open Android Studio:

   ```sh
   npm run android:sync
   npm run android:open
   ```

`android:sync` runs the Vite production build and `npx cap sync android`.
Android push uses the native Capacitor Push Notifications plugin and FCM;
website Web Push remains unchanged. The project uses no React Router, and the
native callback is handled by Capacitor's app URL event.

### Debug APK

In Android Studio, choose **Build → Build Bundle(s) / APK(s) → Build APK(s)**.
The APK is normally at
`android/app/build/outputs/apk/debug/app-debug.apk`.

### Signed release AAB

Choose **Build → Generate Signed Bundle / APK → Android App Bundle**. Select or
create a keystore, keep its files and passwords outside the repository, choose
the `release` variant, and finish. The output is normally at
`android/app/build/outputs/bundle/release/app-release.aab`.

See the repository [README](../README.md) for backend setup, migration order,
and additional deployment notes.
