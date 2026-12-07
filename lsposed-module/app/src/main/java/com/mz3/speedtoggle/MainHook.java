package com.mz3.speedtoggle;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;

import java.util.concurrent.atomic.AtomicReference;

import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;
import de.robv.android.xposed.callbacks.XC_LoadPackage;

public final class MainHook implements IXposedHookLoadPackage {
    static final String TAG = "[MZ3SpeedToggle] ";
    private static final String TARGET_PKG = "cn.ninebot.ninebot";
    private static final String PROBE_ACTIVITY = "cn.ninebot.device.dynamic.sub.DynamicList2Activity";

    private static final AtomicReference<NinebotBleBridge> BRIDGE_REF = new AtomicReference<>(null);
    private static volatile ClassLoader appClassLoader;

    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
        if (!TARGET_PKG.equals(lpparam.packageName) || !TARGET_PKG.equals(lpparam.processName)) {
            return;
        }
        XposedBridge.log(TAG + "handleLoadPackage: main process ready");

        ensureBridge(lpparam.classLoader, "initial");

        XposedHelpers.findAndHookMethod(
                Activity.class,
                "onCreate",
                Bundle.class,
                new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam param) {
                        if (!(param.thisObject instanceof Activity)) return;
                        Activity act = (Activity) param.thisObject;
                        ensureBridge(act.getClass().getClassLoader(), "onCreate:" + act.getClass().getSimpleName());
                    }
                }
        );

        XposedHelpers.findAndHookMethod(
                Activity.class,
                "onResume",
                new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam param) {
                        if (!(param.thisObject instanceof Activity)) return;
                        Activity act = (Activity) param.thisObject;
                        ClassLoader cl = act.getClass().getClassLoader();
                        NinebotBleBridge bridge = ensureBridge(cl, "onResume:" + act.getClass().getSimpleName());
                        if (bridge == null || !SettingsUiInjector.isCandidateActivity(act)) {
                            return;
                        }
                        ClassLoader effectiveCl = appClassLoader != null ? appClassLoader : cl;
                        View decor = act.getWindow() != null ? act.getWindow().getDecorView() : null;
                        if (decor != null) {
                            decor.postDelayed(() -> SettingsUiInjector.injectOrRefresh(act, effectiveCl, bridge), 350L);
                            decor.postDelayed(() -> SettingsUiInjector.injectOrRefresh(act, effectiveCl, bridge), 1100L);
                        }
                    }
                }
        );
    }

    private static NinebotBleBridge ensureBridge(ClassLoader cl, String stage) {
        NinebotBleBridge existing = BRIDGE_REF.get();
        if (existing != null) {
            return existing;
        }
        if (cl == null || XposedHelpers.findClassIfExists(PROBE_ACTIVITY, cl) == null) {
            return null;
        }
        synchronized (BRIDGE_REF) {
            existing = BRIDGE_REF.get();
            if (existing != null) {
                return existing;
            }
            try {
                appClassLoader = cl;
                NinebotBleBridge bridge = NinebotBleBridge.init(cl);
                BRIDGE_REF.set(bridge);
                XposedBridge.log(TAG + "Real ClassLoader hooked at " + stage
                        + " | " + bridge.getDiagnostics());
                return bridge;
            } catch (Throwable t) {
                XposedBridge.log(TAG + "Bridge init failed at " + stage + ": " + t);
                XposedBridge.log(t);
                return null;
            }
        }
    }
}
