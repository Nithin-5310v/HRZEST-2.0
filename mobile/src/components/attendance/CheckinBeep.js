import React, { forwardRef, useImperativeHandle, useRef } from 'react';
import { StyleSheet, View } from 'react-native';
import { WebView } from 'react-native-webview';

import { BEEP_HTML, beepScript } from '../../utils/checkinBeep';

// A hidden WebView that plays the check-in / check-out sounds
// (utils/checkinBeep.js). Mount it while the scanner is open, so it has
// loaded by the time a result arrives, then call ref.current.ok() or
// ref.current.fail(). A sound that can't play is silently skipped: it must
// never get in the way of a check-in.
const CheckinBeep = forwardRef(function CheckinBeep(_props, ref) {
  const webRef = useRef(null);

  useImperativeHandle(ref, () => {
    const play = (kind) => {
      const js = beepScript(kind);
      if (!js) return;
      try {
        webRef.current?.injectJavaScript(js);
      } catch {
        // no sound this time
      }
    };
    return { ok: () => play('ok'), fail: () => play('fail') };
  }, []);

  return (
    <View
      style={styles.hidden}
      pointerEvents="none"
      accessibilityElementsHidden
      importantForAccessibility="no-hide-descendants"
    >
      <WebView
        ref={webRef}
        testID="checkin-beep"
        source={{ html: BEEP_HTML }}
        originWhitelist={['about:*']}
        onShouldStartLoadWithRequest={(req) => (req?.url || '').startsWith('about:')}
        javaScriptEnabled
        mediaPlaybackRequiresUserAction={false}
        allowsInlineMediaPlayback
        style={styles.web}
      />
    </View>
  );
});

const styles = StyleSheet.create({
  hidden: { position: 'absolute', width: 1, height: 1, opacity: 0, left: 0, top: 0 },
  web: { width: 1, height: 1, backgroundColor: 'transparent' },
});

export default CheckinBeep;
