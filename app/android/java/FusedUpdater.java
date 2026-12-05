package in.pheonixlogos3d.fused;

import android.app.DownloadManager;
import android.content.Context;
import android.content.ContentValues;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import java.security.MessageDigest;
import java.nio.charset.StandardCharsets;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.Settings;
import android.util.Base64;
import java.io.FileInputStream;
import java.io.OutputStream;
import androidx.core.content.FileProvider;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/** In-app updater (APK download + installer) and saving/sharing timelapse videos fetched from the printer. */
@CapacitorPlugin(name = "FusedUpdater")
public class FusedUpdater extends Plugin {
    private File apk;

    @PluginMethod
    public void download(final PluginCall call) {
        final String url = call.getString("url");
        if (url == null || !url.startsWith("https://github.com/fusedshaped3d/")) { call.reject("bad url"); return; }
        new Thread(() -> {
            try {
                File dir = new File(getContext().getCacheDir(), "apk"); dir.mkdirs();
                File out = new File(dir, "Fused-app.apk"); if (out.exists()) out.delete();
                HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
                c.setInstanceFollowRedirects(true); c.setConnectTimeout(15000); c.setReadTimeout(30000);
                int code = c.getResponseCode();
                if (code / 100 != 2) throw new Exception("HTTP " + code);
                long total = c.getContentLengthLong(), got = 0; int last = -1;
                try (InputStream in = c.getInputStream(); FileOutputStream fo = new FileOutputStream(out)) {
                    byte[] buf = new byte[65536]; int n;
                    while ((n = in.read(buf)) > 0) {
                        fo.write(buf, 0, n); got += n;
                        int pct = total > 0 ? (int) (got * 100 / total) : -1;
                        if (pct != last) { last = pct; JSObject p = new JSObject(); p.put("percent", pct); p.put("bytes", got); notifyListeners("progress", p); }
                    }
                }
                if (out.length() < 1000000) throw new Exception("download incomplete");
                apk = out;
                JSObject r = new JSObject(); r.put("bytes", out.length()); call.resolve(r);
            } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
        }).start();
    }

    @PluginMethod
    public void install(PluginCall call) {
        try {
            File f = apk != null ? apk : new File(new File(getContext().getCacheDir(), "apk"), "Fused-app.apk");
            if (!f.exists()) { call.reject("no downloaded file"); return; }
            if (Build.VERSION.SDK_INT >= 26 && !getContext().getPackageManager().canRequestPackageInstalls()) {
                Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getContext().getPackageName()));
                s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK); getContext().startActivity(s);
                JSObject r = new JSObject(); r.put("needsPermission", true); call.resolve(r); return;
            }
            Uri u = FileProvider.getUriForFile(getContext(), getContext().getPackageName() + ".fileprovider", f);
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(u, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(i);
            JSObject r = new JSObject(); r.put("needsPermission", false); call.resolve(r);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /** SHA-256 of a signing certificate, as Android compares them. */
    private static String certHash(Signature[] sigs) throws Exception {
        if (sigs == null || sigs.length == 0) return "";
        MessageDigest md = MessageDigest.getInstance("SHA-256");
        byte[] d = md.digest(sigs[0].toByteArray());
        StringBuilder sb = new StringBuilder();
        for (byte x : d) sb.append(String.format("%02X", x));
        return sb.toString();
    }

    @SuppressWarnings("deprecation")
    private static Signature[] sigsOf(PackageInfo info) {
        if (info == null) return null;
        if (Build.VERSION.SDK_INT >= 28 && info.signingInfo != null) return info.signingInfo.getApkContentsSigners();
        return info.signatures;
    }

    /**
     * Can the downloaded APK install over this app? Android refuses when the signing key differs,
     * and the only way through is to uninstall first. Checking here means the app can say so plainly
     * instead of leaving the user with Android's bare "App not installed".
     */
    @PluginMethod
    @SuppressWarnings("deprecation")
    public void installCheck(PluginCall call) {
        JSObject r = new JSObject();
        try {
            File f = apk != null ? apk : new File(new File(getContext().getCacheDir(), "apk"), "Fused-app.apk");
            r.put("haveFile", f.exists());
            PackageManager pm = getContext().getPackageManager();
            int flag = Build.VERSION.SDK_INT >= 28 ? PackageManager.GET_SIGNING_CERTIFICATES : PackageManager.GET_SIGNATURES;
            String mine = certHash(sigsOf(pm.getPackageInfo(getContext().getPackageName(), flag)));
            String theirs = f.exists() ? certHash(sigsOf(pm.getPackageArchiveInfo(f.getAbsolutePath(), flag))) : "";
            r.put("sameKey", !mine.isEmpty() && mine.equals(theirs));
            r.put("known", !mine.isEmpty() && !theirs.isEmpty());
            if (Build.VERSION.SDK_INT >= 26) r.put("canInstall", pm.canRequestPackageInstalls());
            call.resolve(r);
        } catch (Exception e) { r.put("known", false); r.put("sameKey", true); call.resolve(r); }
    }

    /**
     * Copy the downloaded APK into Downloads/Fused. Uninstalling the app wipes its cache, so the
     * update file has to live outside the app before the user can uninstall and install it again.
     */
    @PluginMethod
    public void saveApk(PluginCall call) {
        try {
            File f = apk != null ? apk : new File(new File(getContext().getCacheDir(), "apk"), "Fused-app.apk");
            if (!f.exists()) { call.reject("no downloaded file"); return; }
            JSObject r = new JSObject();
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues v = new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, "Fused-app.apk");
                v.put(MediaStore.MediaColumns.MIME_TYPE, "application/vnd.android.package-archive");
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/Fused");
                Uri u = getContext().getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (u == null) throw new Exception("Downloads not available");
                try (InputStream in = new FileInputStream(f); OutputStream o = getContext().getContentResolver().openOutputStream(u)) {
                    byte[] buf = new byte[65536]; int n; while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
                }
                r.put("where", "Downloads/Fused/Fused-app.apk");
            } else {
                File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Fused"); dir.mkdirs();
                File out = new File(dir, "Fused-app.apk");
                try (InputStream in = new FileInputStream(f); FileOutputStream o = new FileOutputStream(out)) {
                    byte[] buf = new byte[65536]; int n; while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
                }
                r.put("where", out.getAbsolutePath());
            }
            call.resolve(r);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /**
     * Hand the download to Android's own Download manager. Its "download complete" notification is
     * posted by the system, so it is still there after this app is uninstalled: the user taps it and
     * Android installs the new build. Without this the file would have to be hunted for in Files.
     */
    @PluginMethod
    public void systemDownload(PluginCall call) {
        try {
            String url = String.valueOf(call.getString("url", ""));
            DownloadManager dm = (DownloadManager) getContext().getSystemService(Context.DOWNLOAD_SERVICE);
            if (dm == null) { call.reject("no download manager"); return; }
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            r.setTitle("FusedCloud update");
            r.setDescription("Tap when it finishes to install");
            r.setMimeType("application/vnd.android.package-archive");
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, "Fused-app.apk");
            long id = dm.enqueue(r);
            JSObject o = new JSObject(); o.put("id", id); call.resolve(o);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /** Open Android's uninstall screen for this app (needed once when the signing key changes). */
    @PluginMethod
    public void uninstall(PluginCall call) {
        try {
            Intent i = new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + getContext().getPackageName()));
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(i);
            call.resolve();
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /** Write a text file (the setup backup) to the phone's Downloads folder. */
    @PluginMethod
    public void saveText(PluginCall call) {
        try {
            String name = new File(String.valueOf(call.getString("name", "FusedCloud-backup.json"))).getName().replaceAll("[^A-Za-z0-9._ -]", "_");
            byte[] data = String.valueOf(call.getString("text", "")).getBytes(StandardCharsets.UTF_8);
            JSObject r = new JSObject();
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues v = new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
                v.put(MediaStore.MediaColumns.MIME_TYPE, "application/json");
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/Fused");
                Uri u = getContext().getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (u == null) throw new Exception("Downloads not available");
                try (OutputStream o = getContext().getContentResolver().openOutputStream(u)) { o.write(data); }
                r.put("where", "Downloads/Fused/" + name);
            } else {
                File dir = new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Fused"); dir.mkdirs();
                File out = new File(dir, name);
                try (FileOutputStream o = new FileOutputStream(out)) { o.write(data); }
                r.put("where", out.getAbsolutePath());
            }
            call.resolve(r);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    private File tlFile(String name) {
        String n = new File(String.valueOf(name)).getName().replaceAll("[^A-Za-z0-9._ -]", "_");
        File dir = new File(getContext().getCacheDir(), "tl"); dir.mkdirs();
        return new File(dir, n);
    }

    /** Append one base64 chunk of a timelapse video to a file in the app cache (offset 0 starts a new file). */
    @PluginMethod
    public void saveChunk(PluginCall call) {
        try {
            File f = tlFile(call.getString("name"));
            long off = call.getLong("offset", 0L);
            if (off == 0 && f.exists()) f.delete();
            byte[] b = Base64.decode(call.getString("data", ""), Base64.DEFAULT);
            try (FileOutputStream fo = new FileOutputStream(f, true)) { fo.write(b); }
            JSObject r = new JSObject(); r.put("bytes", f.length()); call.resolve(r);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /** Copy the finished video into the phone's gallery (Movies/Fused). */
    @PluginMethod
    public void saveToGallery(PluginCall call) {
        try {
            File f = tlFile(call.getString("name"));
            if (!f.exists()) { call.reject("no file"); return; }
            String mime = f.getName().toLowerCase().endsWith(".gif") ? "image/gif" : f.getName().toLowerCase().endsWith(".webm") ? "video/webm" : "video/mp4";
            JSObject r = new JSObject();
            if (Build.VERSION.SDK_INT >= 29) {
                ContentValues v = new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, f.getName());
                v.put(MediaStore.MediaColumns.MIME_TYPE, mime);
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_MOVIES + "/Fused");
                Uri u = getContext().getContentResolver().insert(MediaStore.Video.Media.EXTERNAL_CONTENT_URI, v);
                if (u == null) throw new Exception("gallery not available");
                try (InputStream in = new FileInputStream(f); OutputStream o = getContext().getContentResolver().openOutputStream(u)) {
                    byte[] buf = new byte[65536]; int n; while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
                }
                r.put("where", "Movies/Fused");
            } else {
                File dir = new File(getContext().getExternalFilesDir(Environment.DIRECTORY_MOVIES), "Fused"); dir.mkdirs();
                File out = new File(dir, f.getName());
                try (InputStream in = new FileInputStream(f); FileOutputStream o = new FileOutputStream(out)) {
                    byte[] buf = new byte[65536]; int n; while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
                }
                r.put("where", out.getAbsolutePath());
            }
            call.resolve(r);
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }

    /** Open Android's share sheet for a downloaded video (WhatsApp, Drive, etc.). */
    @PluginMethod
    public void share(PluginCall call) {
        try {
            File f = tlFile(call.getString("name"));
            if (!f.exists()) { call.reject("no file"); return; }
            Uri u = FileProvider.getUriForFile(getContext(), getContext().getPackageName() + ".fileprovider", f);
            Intent i = new Intent(Intent.ACTION_SEND);
            i.setType(f.getName().toLowerCase().endsWith(".gif") ? "image/gif" : "video/*");
            i.putExtra(Intent.EXTRA_STREAM, u);
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            Intent c = Intent.createChooser(i, "Share timelapse"); c.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(c);
            call.resolve();
        } catch (Exception e) { call.reject(String.valueOf(e.getMessage())); }
    }
}
