import React, { useMemo } from 'react';
import {
  View,
  Text,
  StyleSheet,
} from 'react-native';

import { Ionicons } from '@expo/vector-icons';
import AppButton from './AppButton';
import { useTheme } from '../../store/ThemeContext';

export default function EmptyState({

  icon = 'folder-open-outline',

  title = 'Nothing here yet',

  description = 'There is currently no data to display.',

  buttonText,

  onPress,

}) {

  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  return (

    <View style={styles.container}>

      <View style={styles.iconBox}>

        <Ionicons
          name={icon}
          size={54}
          color={colors.primaryText}
        />

      </View>

      <Text style={styles.title}>
        {title}
      </Text>

      <Text style={styles.description}>
        {description}
      </Text>

      {buttonText && (

        <View style={styles.buttonContainer}>

          <AppButton
            title={buttonText}
            icon="add-outline"
            onPress={onPress}
            fullWidth={false}
          />

        </View>

      )}

    </View>

  );

}

const makeStyles = (colors) => StyleSheet.create({

  container: {

    backgroundColor: colors.card,

    borderRadius: 24,

    paddingVertical: 48,

    paddingHorizontal: 24,

    justifyContent: 'center',

    alignItems: 'center',

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: '#000',

    shadowOpacity: 0.05,

    shadowRadius: 14,

    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 4,

  },

  iconBox: {

    width: 92,

    height: 92,

    borderRadius: 46,

    backgroundColor: colors.primaryLight,

    justifyContent: 'center',

    alignItems: 'center',

    marginBottom: 20,

  },

  title: {

    fontSize: 20,

    fontWeight: '700',

    color: colors.text,

    textAlign: 'center',

  },

  description: {

    marginTop: 10,

    fontSize: 14,

    color: colors.textSecondary,

    lineHeight: 22,

    textAlign: 'center',

    paddingHorizontal: 18,

  },

  buttonContainer: {

    marginTop: 28,

  },

});