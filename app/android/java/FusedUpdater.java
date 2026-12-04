package in.pheonixlogos3d.fused;

import android.content.ContentValues;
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
