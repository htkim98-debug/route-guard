package io.github.htkim98debug.routeguard;

import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.util.Log;
import com.android.billingclient.api.AcknowledgePurchaseParams;
import com.android.billingclient.api.BillingClient;
import com.android.billingclient.api.BillingClientStateListener;
import com.android.billingclient.api.BillingFlowParams;
import com.android.billingclient.api.BillingResult;
import com.android.billingclient.api.PendingPurchasesParams;
import com.android.billingclient.api.ProductDetails;
import com.android.billingclient.api.Purchase;
import com.android.billingclient.api.QueryProductDetailsParams;
import com.android.billingclient.api.QueryPurchasesParams;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.List;

/**
 * Free trial and the one-time Google Play purchase that unlocks Route Guard.
 * - The trial is a number of driving days (the page decides how many); each day a real trip starts
 *   is recorded here, with the first time the app was opened. Kept in the app's settings, which
 *   Android backs up, so reinstalling on the same Google account keeps them.
 * - The purchase is the one-time product PRODUCT in Play Console; its price is set there.
 * - Only installs from Google Play are limited; test copies installed from the APK are not.
 */
@CapacitorPlugin(name = "Licence")
public class Licence extends Plugin {
    private static final String TAG = "RouteGuard";
    static final String PRODUCT = "route_guard_unlock";
    private static final String PREFS = "rg_licence";

    private BillingClient billing;
    private ProductDetails product;
    private final List<PluginCall> waiting = new ArrayList<>();
    private PluginCall buying;

    @Override
    public void load() {
        SharedPreferences p = prefs();
        if (p.getLong("first", 0) == 0) p.edit().putLong("first", System.currentTimeMillis()).apply();
        billing = BillingClient.newBuilder(getContext())
            .setListener(this::onPurchases)
            .enablePendingPurchases(PendingPurchasesParams.newBuilder().enableOneTimeProducts().build())
            .build();
    }

    private SharedPreferences prefs() { return getContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE); }

    private boolean fromPlay() {
        try {
            PackageManager pm = getContext().getPackageManager();
            String pkg = getContext().getPackageName();
            String by = Build.VERSION.SDK_INT >= 30
                ? pm.getInstallSourceInfo(pkg).getInstallingPackageName()
                : pm.getInstallerPackageName(pkg);
            return "com.android.vending".equals(by);
        } catch (Exception e) { return false; }
    }

    private JSObject state(String note) {
        SharedPreferences p = prefs();
        JSObject o = new JSObject();
        o.put("store", fromPlay());
        o.put("first", p.getLong("first", System.currentTimeMillis()));
        o.put("now", System.currentTimeMillis());
        o.put("owned", p.getBoolean("owned", false));
        com.getcapacitor.JSArray days = new com.getcapacitor.JSArray();
        for (String d : p.getStringSet("days", Collections.emptySet())) days.put(d);
        o.put("days", days);
        o.put("pending", p.getBoolean("pending", false));
        o.put("price", product != null && product.getOneTimePurchaseOfferDetails() != null
            ? product.getOneTimePurchaseOfferDetails().getFormattedPrice() : null);
        if (note != null) o.put("note", note);
        return o;
    }

    /** Connect to Google Play, then check purchases and the price; every waiting call gets the result. */
    private void refresh(PluginCall call) {
        synchronized (waiting) {
            waiting.add(call);
            if (waiting.size() > 1) return;
        }
        if (billing.isReady()) { check(); return; }
        billing.startConnection(new BillingClientStateListener() {
            @Override public void onBillingSetupFinished(BillingResult r) {
                if (r.getResponseCode() == BillingClient.BillingResponseCode.OK) check();
                else answer("Google Play not reachable (" + r.getResponseCode() + ")");
            }
            @Override public void onBillingServiceDisconnected() { }
        });
    }

    private void check() {
        billing.queryPurchasesAsync(
            QueryPurchasesParams.newBuilder().setProductType(BillingClient.ProductType.INAPP).build(),
            (r, list) -> {
                if (r.getResponseCode() == BillingClient.BillingResponseCode.OK) take(list, true);
                QueryProductDetailsParams q = QueryProductDetailsParams.newBuilder().setProductList(Collections.singletonList(
                    QueryProductDetailsParams.Product.newBuilder().setProductId(PRODUCT)
                        .setProductType(BillingClient.ProductType.INAPP).build())).build();
                billing.queryProductDetailsAsync(q, (r2, res) -> {
                    List<ProductDetails> l = res == null ? null : res.getProductDetailsList();
                    if (l != null && !l.isEmpty()) product = l.get(0);
                    answer(r2.getResponseCode() == BillingClient.BillingResponseCode.OK ? null
                        : "price not available (" + r2.getResponseCode() + ")");
                });
            });
    }

    private void answer(String note) {
        List<PluginCall> calls;
        synchronized (waiting) { calls = new ArrayList<>(waiting); waiting.clear(); }
        JSObject o = state(note);
        for (PluginCall c : calls) c.resolve(o);
    }

    /** Record what Google Play says this account owns. complete = the whole list (a refund removes it). */
    private void take(List<Purchase> list, boolean complete) {
        boolean owned = false, pending = false;
        if (list != null) for (Purchase pu : list) {
            if (!pu.getProducts().contains(PRODUCT)) continue;
            if (pu.getPurchaseState() == Purchase.PurchaseState.PURCHASED) {
                owned = true;
                if (!pu.isAcknowledged()) billing.acknowledgePurchase(
                    AcknowledgePurchaseParams.newBuilder().setPurchaseToken(pu.getPurchaseToken()).build(),
                    r -> Log.i(TAG, "purchase acknowledged: " + r.getResponseCode()));
            } else if (pu.getPurchaseState() == Purchase.PurchaseState.PENDING) pending = true;
        }
        SharedPreferences p = prefs();
        if (complete || owned) p.edit().putBoolean("owned", owned).putBoolean("pending", pending && !owned).apply();
        else if (pending) p.edit().putBoolean("pending", true).apply();
        Log.i(TAG, "licence: owned " + owned + ", pending " + pending);
    }

    private void onPurchases(BillingResult r, List<Purchase> list) {
        PluginCall c = buying; buying = null;
        int code = r.getResponseCode();
        if (code == BillingClient.BillingResponseCode.OK) take(list, false);
        else if (code == BillingClient.BillingResponseCode.ITEM_ALREADY_OWNED) prefs().edit().putBoolean("owned", true).apply();
        if (c == null) return;
        c.resolve(state(code == BillingClient.BillingResponseCode.OK || code == BillingClient.BillingResponseCode.ITEM_ALREADY_OWNED ? null
            : code == BillingClient.BillingResponseCode.USER_CANCELED ? "cancelled" : "purchase failed (" + code + ")"));
    }

    @PluginMethod
    public void status(PluginCall call) { refresh(call); }

    @PluginMethod
    public void cached(PluginCall call) { call.resolve(state(null)); }

    /** A real trip started today ("day" = the phone's local date, e.g. 2026-12-10). */
    @PluginMethod
    public void useDay(PluginCall call) {
        String day = call.getString("day", "");
        SharedPreferences p = prefs();
        Set<String> days = new HashSet<>(p.getStringSet("days", Collections.emptySet()));
        if (!day.isEmpty() && days.add(day)) p.edit().putStringSet("days", days).apply();
        call.resolve(state(null));
    }

    @PluginMethod
    public void buy(PluginCall call) {
        if (product == null || !billing.isReady()) {
            call.resolve(state("Google Play not reachable: check the internet connection and try again")); return;
        }
        buying = call;
        BillingFlowParams f = BillingFlowParams.newBuilder().setProductDetailsParamsList(Collections.singletonList(
            BillingFlowParams.ProductDetailsParams.newBuilder().setProductDetails(product).build())).build();
        getActivity().runOnUiThread(() -> {
            BillingResult r = billing.launchBillingFlow(getActivity(), f);
            if (r.getResponseCode() != BillingClient.BillingResponseCode.OK && buying == call) {
                buying = null; call.resolve(state("purchase failed (" + r.getResponseCode() + ")"));
            }
        });
    }

    @Override
    protected void handleOnResume() {
        if (billing != null && billing.isReady()) check();   // a pending payment may have gone through
    }

    @Override
    protected void handleOnDestroy() { if (billing != null) billing.endConnection(); }
}
