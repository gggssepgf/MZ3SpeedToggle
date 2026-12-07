package com.mz3.speedtoggle;

import android.app.Activity;
import android.content.Context;
import android.content.res.Configuration;
import android.graphics.Color;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.CompoundButton;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import java.lang.ref.WeakReference;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;

import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;

/**
 * Injects a native Ninebot SettingItem2 ("真实车速显示") exclusively inside the "九号实验室"
 * (DynamicList2Activity) page, matching native typography, divider, SwitchView widget,
 * loading indicator, and Bluetooth-disconnected greyed-out state.
 */
public final class SettingsUiInjector {
    private static final String TAG = MainHook.TAG;
    private static final String ROW_TAG = "mz3_lab_speed_toggle_v2";
    private static final String LAB_ACTIVITY = "cn.ninebot.device.dynamic.sub.DynamicList2Activity";
    private static final String SETTING_ITEM2_CLASS = "cn.ninebot.commonres.widget.SettingItem2";
    private static final String SWITCH_VIEW_CLASS = "cn.ninebot.commonres.widget.SwitchView";
    private static final String TOAST_UTILS_CLASS = "cn.ninebot.commonlibs.util.ToastUtils";

    private static final String TITLE_TEXT = "真实车速显示";
    private static final String DESC_TEXT = "开启后仪表解除 25 km/h 表显上限，实时显示真实车速。";
    private static final float DISABLED_ALPHA = 0.35f;

    private SettingsUiInjector() {
    }

    public static boolean isCandidateActivity(Activity activity) {
        return LAB_ACTIVITY.equals(activity.getClass().getName());
    }

    public static void injectOrRefresh(Activity activity, ClassLoader appCl, NinebotBleBridge bridge) {
        try {
            if (activity.isFinishing() || activity.isDestroyed() || !isCandidateActivity(activity)) {
                return;
            }
            View root = activity.findViewById(android.R.id.content);
            if (!(root instanceof ViewGroup)) {
                return;
            }
            // Only inject on the "九号实验室" page (not other DynamicList2Activity subpages)
            if (!isLabPage((ViewGroup) root)) {
                return;
            }

            View existing = root.findViewWithTag(ROW_TAG);
            if (existing != null) {
                Object holderObj = existing.getTag();
                // Existing view uses ROW_TAG as its tag; retrieve controller via map-free wrapper check
                if (existing instanceof LabToggleHost) {
                    ((LabToggleHost) existing).syncWithBluetooth();
                }
                return;
            }

            LinearLayout container = findContainer(activity, (ViewGroup) root);
            if (container == null || container.getChildCount() == 0) {
                return;
            }

            LabToggleHost host = new LabToggleHost(activity, appCl, bridge, container);
            host.setTag(ROW_TAG);

            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
            );
            container.addView(host, lp);
            XposedBridge.log(TAG + "Injected native lab row into 九号实验室 (children="
                    + container.getChildCount() + ")");
            host.syncWithBluetooth();
        } catch (Throwable t) {
            XposedBridge.log(TAG + "injectOrRefresh failed: " + t);
            XposedBridge.log(t);
        }
    }

    private static boolean isLabPage(ViewGroup group) {
        for (int i = 0; i < group.getChildCount(); i++) {
            View child = group.getChildAt(i);
            if (child instanceof TextView) {
                CharSequence cs = ((TextView) child).getText();
                if (cs != null && cs.toString().contains("实验室")) {
                    return true;
                }
            } else if (child instanceof ViewGroup) {
                if (isLabPage((ViewGroup) child)) {
                    return true;
                }
            }
        }
        return false;
    }

    private static LinearLayout findContainer(Activity activity, ViewGroup root) {
        int containerId = activity.getResources().getIdentifier(
                "container", "id", activity.getPackageName());
        if (containerId != 0) {
            View v = activity.findViewById(containerId);
            if (v instanceof LinearLayout
                    && ((LinearLayout) v).getOrientation() == LinearLayout.VERTICAL) {
                return (LinearLayout) v;
            }
        }
        return findLargestVerticalLinear(root);
    }

    private static LinearLayout findLargestVerticalLinear(ViewGroup group) {
        LinearLayout best = null;
        int bestChildren = -1;
        for (int i = 0; i < group.getChildCount(); i++) {
            View child = group.getChildAt(i);
            if (child instanceof LinearLayout
                    && ((LinearLayout) child).getOrientation() == LinearLayout.VERTICAL) {
                LinearLayout ll = (LinearLayout) child;
                if (ll.getChildCount() > bestChildren) {
                    best = ll;
                    bestChildren = ll.getChildCount();
                }
            }
            if (child instanceof ViewGroup) {
                LinearLayout sub = findLargestVerticalLinear((ViewGroup) child);
                if (sub != null && sub.getChildCount() > bestChildren) {
                    best = sub;
                    bestChildren = sub.getChildCount();
                }
            }
        }
        return best;
    }

    /**
     * Self-contained native row wrapper holding either Ninebot's native SettingItem2
     * or a pixel-matched fallback, plus live Bluetooth connection state syncing.
     */
    private static final class LabToggleHost extends LinearLayout
            implements NinebotBleBridge.ConnectionStateObserver {

        private final WeakReference<Activity> activityRef;
        private final ClassLoader appCl;
        private final NinebotBleBridge bridge;
        private final View nativeSettingItem; // cn.ninebot.commonres.widget.SettingItem2 (if available)
        private final View contentRow;
        private final CompoundButton switchButton;
        private final Method setCheckedNoEventMethod;
        private final Method setSwitchLoadingMethod;
        private boolean suppressChange = false;
        private boolean busy = false;
        private boolean lastKnownUnlocked = false;

        LabToggleHost(Activity activity, ClassLoader appCl, NinebotBleBridge bridge, LinearLayout siblingContainer) {
            super(activity);
            this.activityRef = new WeakReference<>(activity);
            this.appCl = appCl;
            this.bridge = bridge;
            setOrientation(VERTICAL);
            setBackgroundColor(Color.TRANSPARENT);

            View nativeItem = null;
            CompoundButton sw = null;
            Method noEventMethod = null;
            Method loadingMethod = null;

            // 1. Try instantiating Ninebot's exact native SettingItem2 widget (same as "凌波微步")
            try {
                Class<?> itemCls = XposedHelpers.findClassIfExists(SETTING_ITEM2_CLASS, appCl);
                if (itemCls != null) {
                    Constructor<?> ctor = itemCls.getConstructor(Context.class);
                    Object obj = ctor.newInstance(activity);
                    if (obj instanceof View) {
                        nativeItem = (View) obj;
                        configureNativeSettingItem(nativeItem, siblingContainer);
                        Object swObj = XposedHelpers.callMethod(nativeItem, "getSwitchView");
                        if (swObj instanceof CompoundButton) {
                            sw = (CompoundButton) swObj;
                            sw.setVisibility(VISIBLE);
                            // IMPORTANT: getMethod() walks superclass com.kyleduo.switchbutton.SwitchButton!
                            noEventMethod = findPublicMethod(sw.getClass(), "setCheckedImmediatelyNoEvent", boolean.class);
                            if (noEventMethod == null) {
                                noEventMethod = findPublicMethod(sw.getClass(), "setCheckedImmediately", boolean.class);
                            }
                        }
                        loadingMethod = findPublicMethod(nativeItem.getClass(), "setSwitchLoading", boolean.class);
                    }
                }
            } catch (Throwable t) {
                XposedBridge.log(TAG + "Native SettingItem2 init fallback: " + t);
                nativeItem = null;
                sw = null;
            }

            if (nativeItem != null && sw != null) {
                this.nativeSettingItem = nativeItem;
                this.contentRow = nativeItem;
                this.switchButton = sw;
                this.setCheckedNoEventMethod = noEventMethod;
                this.setSwitchLoadingMethod = loadingMethod;
                addView(nativeItem, new LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT
                ));
            } else {
                // 2. Fallback: clean native-matched transparent row using Ninebot's SwitchView if available
                this.nativeSettingItem = null;
                this.setSwitchLoadingMethod = null;
                LinearLayout row = buildFallbackRow(activity, appCl, siblingContainer);
                this.contentRow = row;
                this.switchButton = (CompoundButton) row.getChildAt(1);
                this.setCheckedNoEventMethod = findPublicMethod(
                        switchButton.getClass(), "setCheckedImmediatelyNoEvent", boolean.class);
                addView(row, new LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.WRAP_CONTENT
                ));
                addView(buildDivider(activity));
            }

            XposedBridge.log(TAG + "LabToggleHost switch=" + switchButton.getClass().getName()
                    + " initialChecked=" + switchButton.isChecked()
                    + " noEventMethod=" + (setCheckedNoEventMethod != null));

            // Always start visually OFF (matching firmware default OFF) until BLE readback confirms ON
            setCheckedSilently(false);
            post(() -> setCheckedSilently(lastKnownUnlocked));
            bindListeners();
            bridge.addConnectionObserver(this);
        }

        private static Method findPublicMethod(Class<?> cls, String name, Class<?>... params) {
            try {
                Method m = cls.getMethod(name, params);
                m.setAccessible(true);
                return m;
            } catch (Throwable ignored) {
                return null;
            }
        }

        private void configureNativeSettingItem(View item, LinearLayout siblingContainer) {
            item.setBackgroundColor(Color.TRANSPARENT);
            try {
                XposedHelpers.callMethod(item, "setSettingType", 2);
            } catch (Throwable ignored) {
            }
            XposedHelpers.callMethod(item, "setTitle", (CharSequence) TITLE_TEXT);
            XposedHelpers.callMethod(item, "setExplain", (CharSequence) DESC_TEXT);

            // Hide unused icon / right arrow / value text to match "凌波微步"
            try {
                Object icon = XposedHelpers.callMethod(item, "getIconView");
                if (icon instanceof ImageView) ((ImageView) icon).setVisibility(GONE);
            } catch (Throwable ignored) {
            }
            try {
                Object arrow = XposedHelpers.callMethod(item, "getIvGo");
                if (arrow instanceof ImageView) ((ImageView) arrow).setVisibility(GONE);
            } catch (Throwable ignored) {
            }
            try {
                Object tvContent = XposedHelpers.callMethod(item, "getTvContentView");
                if (tvContent instanceof TextView) ((TextView) tvContent).setVisibility(GONE);
            } catch (Throwable ignored) {
            }

            // Copy exact margins/padding from an existing SettingItem2 sibling (e.g. "凌波微步")
            for (int i = siblingContainer.getChildCount() - 1; i >= 0; i--) {
                View sib = siblingContainer.getChildAt(i);
                if (sib.getClass().getName().equals(SETTING_ITEM2_CLASS)) {
                    item.setPadding(
                            sib.getPaddingLeft(),
                            sib.getPaddingTop(),
                            sib.getPaddingRight(),
                            sib.getPaddingBottom()
                    );
                    if (sib.getLayoutParams() instanceof MarginLayoutParams) {
                        MarginLayoutParams smp = (MarginLayoutParams) sib.getLayoutParams();
                        LayoutParams lp = new LayoutParams(
                                ViewGroup.LayoutParams.MATCH_PARENT,
                                ViewGroup.LayoutParams.WRAP_CONTENT
                        );
                        lp.setMargins(smp.leftMargin, smp.topMargin, smp.rightMargin, smp.bottomMargin);
                        item.setLayoutParams(lp);
                    }
                    break;
                }
            }
        }

        private LinearLayout buildFallbackRow(Activity activity, ClassLoader appCl, LinearLayout siblingContainer) {
            boolean night = (activity.getResources().getConfiguration().uiMode
                    & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
            int titleColor = night ? Color.rgb(238, 240, 244) : Color.rgb(24, 28, 36);
            int descColor = night ? Color.rgb(138, 143, 153) : Color.rgb(122, 128, 140);

            LinearLayout row = new LinearLayout(activity);
            row.setOrientation(HORIZONTAL);
            row.setGravity(Gravity.TOP);
            row.setBackgroundColor(Color.TRANSPARENT);
            row.setPadding(dp(activity, 20), dp(activity, 18), dp(activity, 20), dp(activity, 18));

            LinearLayout textCol = new LinearLayout(activity);
            textCol.setOrientation(VERTICAL);
            LayoutParams textLp = new LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
            textLp.rightMargin = dp(activity, 16);
            row.addView(textCol, textLp);

            TextView title = new TextView(activity);
            title.setText(TITLE_TEXT);
            title.setTextColor(titleColor);
            title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
            textCol.addView(title);

            TextView desc = new TextView(activity);
            desc.setText(DESC_TEXT);
            desc.setTextColor(descColor);
            desc.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
            desc.setPadding(0, dp(activity, 6), 0, 0);
            textCol.addView(desc);

            CompoundButton sw = null;
            try {
                Class<?> swCls = XposedHelpers.findClassIfExists(SWITCH_VIEW_CLASS, appCl);
                if (swCls != null) {
                    Object obj = swCls.getConstructor(Context.class).newInstance(activity);
                    if (obj instanceof CompoundButton) {
                        sw = (CompoundButton) obj;
                    }
                }
            } catch (Throwable ignored) {
            }
            if (sw == null) {
                sw = new Switch(activity);
            }
            row.addView(sw, new LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT
            ));
            return row;
        }

        private View buildDivider(Activity activity) {
            boolean night = (activity.getResources().getConfiguration().uiMode
                    & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
            View line = new View(activity);
            line.setBackgroundColor(night ? 0x1AFFFFFF : 0x14000000);
            LayoutParams lp = new LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1);
            int marginH = dp(activity, 20);
            lp.setMargins(marginH, 0, marginH, 0);
            line.setLayoutParams(lp);
            return line;
        }

        private void bindListeners() {
            OnClickListener disconnectedClickListener = v -> {
                if (!bridge.isBluetoothConnected()) {
                    showNativeDisconnectPrompt();
                }
            };
            setOnClickListener(disconnectedClickListener);
            contentRow.setOnClickListener(disconnectedClickListener);

            switchButton.setOnCheckedChangeListener((buttonView, isChecked) -> {
                if (suppressChange) return;
                if (!bridge.isBluetoothConnected()) {
                    setCheckedSilently(lastKnownUnlocked);
                    applyDisconnectedUi();
                    showNativeDisconnectPrompt();
                    return;
                }
                if (busy) {
                    setCheckedSilently(lastKnownUnlocked);
                    return;
                }
                busy = true;
                setLoading(true);
                switchButton.setEnabled(false);

                bridge.writeSpeedUnlockState(isChecked, new NinebotBleBridge.StateCallback() {
                    @Override
                    public void onResult(boolean unlocked, int rawValue) {
                        busy = false;
                        lastKnownUnlocked = unlocked;
                        setLoading(false);
                        setCheckedSilently(unlocked);
                        boolean connected = bridge.isBluetoothConnected();
                        applyConnectedVisual(connected);
                    }

                    @Override
                    public void onError(String message) {
                        busy = false;
                        setLoading(false);
                        setCheckedSilently(lastKnownUnlocked);
                        boolean connected = bridge.isBluetoothConnected();
                        applyConnectedVisual(connected);
                        showNativeToast(message);
                    }
                });
            });
        }

        private void showNativeDisconnectPrompt() {
            Activity act = activityRef.get();
            if (act == null || act.isFinishing()) return;
            String text = "请先连接车辆蓝牙";
            try {
                int resId = act.getResources().getIdentifier(
                        "nb_bt_disconnect", "string", act.getPackageName());
                if (resId != 0) {
                    String s = act.getString(resId);
                    if (s != null && !s.isEmpty()) {
                        text = s;
                    }
                }
            } catch (Throwable ignored) {
            }
            showNativeToast(text);
        }

        private void showNativeToast(String message) {
            Activity act = activityRef.get();
            if (act == null || act.isFinishing() || message == null) return;
            try {
                Class<?> toastCls = XposedHelpers.findClassIfExists(TOAST_UTILS_CLASS, appCl);
                if (toastCls != null) {
                    Method m = findPublicMethod(toastCls, "showToast", Context.class, String.class, boolean.class);
                    if (m != null) {
                        m.invoke(null, act, message, false);
                        return;
                    }
                }
            } catch (Throwable t) {
                XposedBridge.log(TAG + "ToastUtils.showToast fallback: " + t);
            }
            Toast.makeText(act, message, Toast.LENGTH_SHORT).show();
        }

        void syncWithBluetooth() {
            if (!bridge.isBluetoothConnected()) {
                applyDisconnectedUi();
                return;
            }
            if (busy) return;
            busy = true;
            contentRow.setAlpha(1.0f);
            switchButton.setEnabled(false);
            setLoading(true);

            bridge.readSpeedUnlockState(new NinebotBleBridge.StateCallback() {
                @Override
                public void onResult(boolean unlocked, int rawValue) {
                    busy = false;
                    lastKnownUnlocked = unlocked;
                    setLoading(false);
                    setCheckedSilently(unlocked);
                    applyConnectedVisual(bridge.isBluetoothConnected());
                }

                @Override
                public void onError(String message) {
                    busy = false;
                    setLoading(false);
                    XposedBridge.log(TAG + "read DIS[0xFE] failed: " + message);
                    if (!bridge.isBluetoothConnected()) {
                        applyDisconnectedUi();
                    } else {
                        applyConnectedVisual(true);
                    }
                }
            });
        }

        private void applyDisconnectedUi() {
            busy = false;
            setLoading(false);
            contentRow.setAlpha(DISABLED_ALPHA);
            // Keep row clickable so tapping the greyed-out item shows Ninebot's native BT-disconnect prompt
            contentRow.setEnabled(true);
            contentRow.setClickable(true);
            switchButton.setEnabled(false);
            switchButton.setClickable(false);
        }

        private void applyConnectedVisual(boolean connected) {
            if (!connected) {
                applyDisconnectedUi();
                return;
            }
            contentRow.setAlpha(1.0f);
            contentRow.setEnabled(true);
            switchButton.setEnabled(true);
            switchButton.setClickable(true);
        }

        private void setLoading(boolean loading) {
            if (nativeSettingItem != null && setSwitchLoadingMethod != null) {
                try {
                    setSwitchLoadingMethod.invoke(nativeSettingItem, loading);
                } catch (Throwable ignored) {
                }
            }
        }

        private void setCheckedSilently(boolean checked) {
            suppressChange = true;
            try {
                if (setCheckedNoEventMethod != null) {
                    setCheckedNoEventMethod.invoke(switchButton, checked);
                } else {
                    switchButton.setChecked(checked);
                }
                switchButton.invalidate();
            } catch (Throwable t) {
                XposedBridge.log(TAG + "setCheckedSilently fallback: " + t);
                try {
                    switchButton.setChecked(checked);
                    switchButton.invalidate();
                } catch (Throwable ignored) {
                }
            } finally {
                suppressChange = false;
            }
        }

        @Override
        public void onConnectionStateChanged(boolean connected) {
            Activity act = activityRef.get();
            if (act == null || act.isFinishing() || act.isDestroyed()) return;
            if (connected) {
                syncWithBluetooth();
            } else {
                applyDisconnectedUi();
            }
        }
    }

    private static int dp(Activity activity, int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP,
                value,
                activity.getResources().getDisplayMetrics()
        ));
    }
}
