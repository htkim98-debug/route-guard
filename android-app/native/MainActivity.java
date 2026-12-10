package io.github.htkim98debug.routeguard;

import android.os.Bundle;
import androidx.activity.EdgeToEdge;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        registerPlugin(RouteGuardPlugin.class);
        registerPlugin(Licence.class);
        super.onCreate(savedInstanceState);
        EdgeToEdge.enable(this);
    }
}
