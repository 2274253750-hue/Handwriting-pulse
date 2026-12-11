package app.inkpulse.companion;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.ContentResolver;
import android.content.Intent;
import android.content.res.AssetFileDescriptor;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.ColorSpace;
import android.graphics.ImageDecoder;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.RectF;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Build;
import android.os.CancellationSignal;
import android.os.Handler;
import android.util.Base64;
import com.facebook.react.bridge.Arguments;
import com.facebook.react.bridge.BaseActivityEventListener;
import com.facebook.react.bridge.Promise;
import com.facebook.react.bridge.ReactApplicationContext;
import com.facebook.react.bridge.WritableMap;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Reads a single system-selected document and returns a normalized, metadata-free JPEG. */
final class QuestionImagePicker extends BaseActivityEventListener {
    private static final int REQUEST = 0x4951;
    private static final int MAX_INPUT = 24 * 1024 * 1024;
    private static final int MAX_EDGE = 2048;
    private static final int MAX_JPEG = 2 * 1024 * 1024;
    private final ReactApplicationContext context;
    private final Handler main;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private Activity pickerHost;
    private Promise pending;
    private CancellationSignal signal;

    QuestionImagePicker(ReactApplicationContext context, Handler main) {
        this.context = context;
        this.main = main;
    }

    void open(Promise promise) {
        Activity activity = context.getCurrentActivity();
        if (worker.isShutdown() || activity == null || activity.isFinishing() || activity.isDestroyed()) {
            promise.reject("PICK_IMAGE", "请返回题干页面后重新选择图片。");
            return;
        }
        if (pending != null) {
            promise.reject("PICK_BUSY", "上一张图片仍在打开，请稍候。");
            return;
        }
        pending = promise;
        pickerHost = activity;
        Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType("image/*").addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
        try {
            try {
                activity.startActivityForResult(pick, REQUEST);
            } catch (ActivityNotFoundException unavailable) {
                pick.setAction(Intent.ACTION_GET_CONTENT);
                activity.startActivityForResult(pick, REQUEST);
            }
        } catch (RuntimeException unavailable) {
            finish(promise, null, "无法打开系统图片选择器。请检查平板的文件管理应用。");
        }
    }

    @Override public void onActivityResult(Activity activity, int code, int result, Intent data) {
        if (code != REQUEST || pickerHost != activity || pending == null) return;
        pickerHost = null;
        Promise request = pending;
        if (result == Activity.RESULT_CANCELED) {
            finish(request, null, null);
            return;
        }
        Uri uri = data == null ? null : data.getData();
        if (result != Activity.RESULT_OK || uri == null || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme())) {
            finish(request, null, "没有取得所选图片，请重新选择。");
            return;
        }
        CancellationSignal job = new CancellationSignal();
        signal = job;
        worker.execute(() -> {
            try {
                WritableMap value = prepare(uri, job);
                main.post(() -> finish(request, value, null));
            } catch (ImageProblem e) {
                main.post(() -> finish(request, null, e.getMessage()));
            } catch (IOException | RuntimeException e) {
                main.post(() -> finish(request, null, "无法读取这张图片，请选择可打开的照片或截图。"));
            } catch (OutOfMemoryError e) {
                main.post(() -> finish(request, null, "图片过大，请裁剪题目区域后重新选择。"));
            }
        });
    }

    private void finish(Promise request, WritableMap image, String error) {
        if (pending != request) return;
        pending = null;
        pickerHost = null;
        signal = null;
        if (error == null) request.resolve(image);
        else request.reject("PICK_IMAGE", error);
    }

    void cancel() {
        if (signal != null) signal.cancel();
        if (pending != null) finish(pending, null, "题干页面已关闭，请重新选择图片。");
    }

    void dispose() {
        cancel();
        worker.shutdownNow();
    }

    private static final class ImageProblem extends IOException {
        ImageProblem(String message) { super(message); }
    }

    // Avoid retaining a second full-size copy solely to hand the bytes to the decoder.
    private static final class Buffer extends ByteArrayOutputStream {
        Buffer(int capacity) { super(capacity); }
        byte[] bytes() { return buf; }
    }

    private Buffer read(Uri uri, CancellationSignal job) throws IOException {
        try (AssetFileDescriptor file = context.getContentResolver().openAssetFileDescriptor(uri, "r", job)) {
            if (file == null) throw new IOException();
            long length = file.getLength();
            if (length > MAX_INPUT) throw new ImageProblem("题图超过 24 MB，请裁剪后再选择。");
            Buffer source = new Buffer(length > 0 ? (int)length : 32 * 1024);
            try (InputStream stream = file.createInputStream()) {
                byte[] chunk = new byte[32 * 1024];
                int count;
                while ((count = stream.read(chunk)) != -1) {
                    job.throwIfCanceled();
                    if (count > MAX_INPUT - source.size()) throw new ImageProblem("题图超过 24 MB，请裁剪后再选择。");
                    source.write(chunk, 0, count);
                }
            }
            return source;
        }
    }

    private WritableMap prepare(Uri uri, CancellationSignal job) throws IOException {
        Buffer data = read(uri, job);
        job.throwIfCanceled();
        Bitmap source;
        Matrix orientation = new Matrix();
        if (Build.VERSION.SDK_INT >= 28) {
            // ImageDecoder applies the encoded orientation (including reflections) before output.
            source = ImageDecoder.decodeBitmap(ImageDecoder.createSource(ByteBuffer.wrap(data.bytes(), 0, data.size())),
                    (decoder, info, from) -> {
                        int width = info.getSize().getWidth(), height = info.getSize().getHeight();
                        double scale = scaleFor(width, height);
                        decoder.setTargetSize(scaled(width, scale), scaled(height, scale));
                        decoder.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
                        decoder.setTargetColorSpace(ColorSpace.get(ColorSpace.Named.SRGB));
                    });
        } else {
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data.bytes(), 0, data.size(), options);
            int width = options.outWidth, height = options.outHeight;
            checkDimensions(width, height);
            int sample = 1;
            while (Math.max(width, height) / (sample * 2) >= MAX_EDGE
                    || (long)width * height / sample / sample > 8_000_000L) sample *= 2;
            options.inJustDecodeBounds = false;
            options.inSampleSize = sample;
            source = BitmapFactory.decodeByteArray(data.bytes(), 0, data.size(), options);
            if (source == null) throw new IOException();
            try {
                ExifInterface exif = new ExifInterface(new ByteArrayInputStream(data.bytes(), 0, data.size()));
                setOrientation(orientation, exif.getAttributeInt(ExifInterface.TAG_ORIENTATION, 1));
            } catch (IOException ignored) {
                // Formats without a readable EXIF directory keep their native bitmap orientation.
            }
        }
        Bitmap finalImage = null;
        try {
            job.throwIfCanceled();
            RectF bounds = new RectF(0, 0, source.getWidth(), source.getHeight());
            orientation.mapRect(bounds);
            double scale = scaleFor((int)bounds.width(), (int)bounds.height());
            int width = scaled(bounds.width(), scale), height = scaled(bounds.height(), scale);
            finalImage = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
            Canvas canvas = new Canvas(finalImage);
            canvas.drawColor(Color.WHITE);
            orientation.postTranslate(-bounds.left, -bounds.top);
            orientation.postScale(width / bounds.width(), height / bounds.height());
            canvas.drawBitmap(source, orientation, new Paint(Paint.FILTER_BITMAP_FLAG));
            Buffer jpeg = new Buffer(128 * 1024);
            for (int quality : new int[] {90, 76, 58, 40}) {
                job.throwIfCanceled();
                jpeg.reset();
                if (!finalImage.compress(Bitmap.CompressFormat.JPEG, quality, jpeg)) throw new IOException();
                if (jpeg.size() <= MAX_JPEG) {
                    WritableMap value = Arguments.createMap();
                    value.putInt("width", width);
                    value.putInt("height", height);
                    value.putString("image", Base64.encodeToString(jpeg.bytes(), 0, jpeg.size(), Base64.NO_WRAP));
                    return value;
                }
            }
            throw new ImageProblem("图片细节过多，请裁剪题目区域后再试。");
        } finally {
            source.recycle();
            if (finalImage != null) finalImage.recycle();
        }
    }

    private static void checkDimensions(int width, int height) {
        if (width <= 0 || height <= 0 || width > 65535 || height > 65535 || (long)width * height > 225_000_000L) {
            throw new IllegalArgumentException("Unsupported image dimensions");
        }
    }

    private static double scaleFor(int width, int height) {
        checkDimensions(width, height);
        return Math.min(1d, (double)MAX_EDGE / Math.max(width, height));
    }

    private static int scaled(float side, double scale) {
        return Math.max(1, (int)Math.round(side * scale));
    }

    private static void setOrientation(Matrix matrix, int orientation) {
        switch (orientation) {
            case ExifInterface.ORIENTATION_FLIP_HORIZONTAL: matrix.setScale(-1, 1); break;
            case ExifInterface.ORIENTATION_ROTATE_180: matrix.setRotate(180); break;
            case ExifInterface.ORIENTATION_FLIP_VERTICAL: matrix.setScale(1, -1); break;
            case ExifInterface.ORIENTATION_TRANSPOSE: matrix.setRotate(90); matrix.postScale(-1, 1); break;
            case ExifInterface.ORIENTATION_ROTATE_90: matrix.setRotate(90); break;
            case ExifInterface.ORIENTATION_TRANSVERSE: matrix.setRotate(-90); matrix.postScale(-1, 1); break;
            case ExifInterface.ORIENTATION_ROTATE_270: matrix.setRotate(-90); break;
            default: break;
        }
    }
}
