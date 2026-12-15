import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function EmployeeAnnouncementCard({
  announcements = [],
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.title}>
          Company Announcements
        </Text>
        <Ionicons
          name="notifications-outline"
          size={20}
          color={colors.primaryText}
        />
      </View>

      {announcements.length === 0 ? (
        <View style={{ backgroundColor: colors.card, borderRadius: 16, padding: 24, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border }}>
          <Ionicons name="notifications-off-outline" size={36} color={colors.textLight} />
          <Text style={{ fontSize: 14, fontWeight: "600", color: colors.textSecondary, marginTop: 8 }}>
            No Active Company Announcements
          </Text>
        </View>
      ) : (
        announcements.map((item, index) => (

          <View
            key={index}
            style={styles.card}
          >

            <View
              style={[
                styles.iconBox,
                {
                  backgroundColor:item.bg || colors.primaryLight,
                },
              ]}
            >

              <Ionicons
                name={item.icon}
                size={22}
                color={item.color || colors.primaryText}
              />

            </View>

            <View style={styles.content}>

              <Text style={styles.cardTitle}>
                {item.title}
              </Text>

              <Text style={styles.cardMessage}>
                {item.message}
              </Text>

            </View>

          </View>

        ))
      )}

    </View>

  );

}

const makeStyles = (colors) => StyleSheet.create({

  container:{

    backgroundColor:colors.card,

    borderRadius:22,

    padding:20,

    marginBottom:22,

    borderWidth:1,

    borderColor:colors.border,

    shadowColor:colors.shadow,

    shadowOpacity:.05,

    shadowRadius:14,

    shadowOffset:{
      width:0,
      height:6,
    },

    elevation:4,

  },

  header:{

    flexDirection:"row",

    justifyContent:"space-between",

    alignItems:"center",

    marginBottom:18,

  },

  title:{

    fontSize:18,

    fontWeight:"700",

    color:colors.text,

  },

  card:{

    flexDirection:"row",

    alignItems:"flex-start",

    paddingVertical:14,

    borderBottomWidth:1,

    borderBottomColor:colors.divider,

  },

  iconBox:{

    width:48,

    height:48,

    borderRadius:14,

    justifyContent:"center",

    alignItems:"center",

    marginRight:14,

  },

  content:{

    flex:1,

  },

  cardTitle:{

    fontSize:15,

    fontWeight:"700",

    color:colors.text,

  },

  cardMessage:{

    marginTop:5,

    color:colors.textSecondary,

    lineHeight:20,

    fontSize:13,

  },

});