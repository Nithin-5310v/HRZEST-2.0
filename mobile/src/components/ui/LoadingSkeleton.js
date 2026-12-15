import React, { useEffect, useMemo, useRef } from 'react';
import {
  StyleSheet,
  Animated,
} from 'react-native';

import { useTheme } from '../../store/ThemeContext';

export default function LoadingSkeleton({

  height = 20,

  width = '100%',

  radius = 12,

  style,

}) {

  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const opacity = useRef(new Animated.Value(0.35)).current;

  useEffect(() => {

    Animated.loop(

      Animated.sequence([

        Animated.timing(opacity, {
          toValue: 0.9,
          duration: 700,
          useNativeDriver: true,
        }),

        Animated.timing(opacity, {
          toValue: 0.35,
          duration: 700,
          useNativeDriver: true,
        }),

      ])

    ).start();

  }, []);

  return (

    <Animated.View

      style={[

        styles.skeleton,

        {

          width,

          height,

          borderRadius: radius,

          opacity,

        },

        style,

      ]}

    />

  );

}

const makeStyles = (colors) => StyleSheet.create({

  skeleton: {

    // The border grey: a soft block on a card or the page in both modes.
    backgroundColor: colors.border,

  },

});