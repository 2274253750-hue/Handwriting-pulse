package app.inkpulse.companion;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Handler;
import android.os.Looper;
import com.facebook.react.bridge.*;
import com.facebook.react.modules.core.DeviceEventManagerModule;

public final class InkCompanion extends ReactContextBaseJavaModule implements LifecycleEventListener {
    private static final String CAMERA_CONSENT = "live_camera_consent";
    private final ReactApplicationContext context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final SpeechOutput speech;
    private final QuestionImagePicker questionImages;
    private FrontStream stream;
    private boolean disposed;

    InkCompanion(ReactApplicationContext context) {
        super(context);
        this.context = context;
        this.speech = new SpeechOutput(context, this::speechEvent);
        this.questionImages = new QuestionImagePicker(context, main);
        context.addActivityEventListener(questionImages);
        context.addLifecycleEventListener(this);
    }

    @Override public String getName() { return "InkCompanion"; }
    private void emit(String event, WritableMap payload) {
        if (!disposed && context.hasActiveReactInstance())
            context.getJSModule(DeviceEventManagerModule.RCTDeviceEventEmitter.class).emit(event, payload);
    }
    private void speechEvent(String reason) {
        WritableMap map = Arguments.createMap();
        map.putString("reason", reason);
        emit("InkSpeechStopped", map);
    }
    @ReactMethod public void startCamera(String id, Promise promise) {
        main.post(() -> {
            if (disposed || context.getCurrentActivity() == null ||
                context.getLifecycleState() != com.facebook.react.common.LifecycleState.RESUMED ||
                context.checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                promise.reject("CAMERA", "请在前台允许使用前置摄像头。");
                return;
            }
            if (id == null || !id.matches("[A-Za-z0-9_-]{1,128}")) {
                promise.reject("SHARE", "共享会话已失效。");
                return;
            }
            closeCamera("上次共享已结束。");
            FrontStream fresh = new FrontStream(context, id, promise, (source, reason) ->
                main.post(() -> { if (stream == source) closeCamera(reason); }));
            stream = fresh;
            fresh.start();
        });
    }
    private void closeCamera(String reason) {
        FrontStream old = stream;
        stream = null;
        if (old == null) return;
        old.close(reason);
        WritableMap map = Arguments.createMap();
        map.putString("shareId", old.id);
        map.putString("message", reason);
        emit("InkCompanionStopped", map);
    }
    @ReactMethod public void stopCamera(String cameraId, Promise p) {
        main.post(() -> {
            if (stream != null && stream.id.equals(cameraId)) closeCamera("摄像头已暂停。");
            p.resolve(null);
        });
    }
    @ReactMethod public void hasCameraConsent(Promise p) {
        p.resolve(context.getSharedPreferences("inkpulse", Context.MODE_PRIVATE).getBoolean(CAMERA_CONSENT, false));
    }
    @ReactMethod public void rememberCameraConsent(Promise p) {
        if (context.checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
            context.getSharedPreferences("inkpulse", Context.MODE_PRIVATE).edit().putBoolean(CAMERA_CONSENT, true).apply();
        }
        p.resolve(null);
    }
    @ReactMethod public void speak(String text, Promise p) { main.post(() -> speech.say(text, p)); }
    @ReactMethod public void stopSpeech(Promise p) { main.post(() -> { speech.stop(); p.resolve(null); }); }
    @ReactMethod public void pickQuestionImage(Promise p) { main.post(() -> questionImages.open(p)); }
    @Override public void onHostResume() {}
    @Override public void onHostPause() { closeCamera("离开前台，画面共享已暂停。"); speech.stop(); }
    @Override public void onHostDestroy() { closeCamera("页面已关闭。"); speech.release(); questionImages.cancel(); }
    @Override public void invalidate() {
        context.removeLifecycleEventListener(this);
        context.removeActivityEventListener(questionImages);
        main.post(() -> { disposed = true; closeCamera("共享已结束。"); speech.release(); questionImages.dispose(); });
        super.invalidate();
    }
}
