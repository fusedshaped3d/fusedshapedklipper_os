package in.pheonixlogos3d.fused;

import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(FusedUpdater.class);
        super.onCreate(savedInstanceState);
    }
}
