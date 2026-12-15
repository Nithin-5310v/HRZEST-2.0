import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function EmployeeUpcomingEvents({
  events = [],
  navigation,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <View>
          <Text style={styles.title}>
            Upcoming Events
          </Text>
          <Text style={styles.subtitle}>
            Holidays, events & announcements
          </Text>
        </View>
        {navigation ? (
          <TouchableOpacity accessibilityRole="button"
            style={{ flexDirection: "row", alignItems: "center" }}
            onPress={() => navigation.navigate("Holidays")}
          >
            <Text style={{ color: colors.primaryText, fontWeight: "700", fontSize: 13, marginRight: 2 }}>
              View All
            </Text>
            <Ionicons name="chevron-forward" size={16} color={colors.primaryText} />
          </TouchableOpacity>
        ) : (
          <Ionicons name="calendar-outline" size={20} color={colors.primaryText} />
        )}
      </View>

      {events.length === 0 ? (
        <View style={{ backgroundColor: colors.card, borderRadius: 16, padding: 24, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border }}>
          <Ionicons name="calendar-outline" size={36} color={colors.textLight} />
          <Text style={{ fontSize: 14, fontWeight: "600", color: colors.textSecondary, marginTop: 8 }}>
            No Upcoming Events Scheduled
          </Text>
        </View>
      ) : (
        events.map((item, index) => (
          <TouchableOpacity accessibilityRole="button"
            key={index}
            activeOpacity={0.8}
            style={styles.card}
            onPress={() => navigation && navigation.navigate("Holidays")}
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

            <View style={styles.info}>

              <Text style={styles.eventTitle}>
                {item.title}
              </Text>

              <Text style={styles.eventSubtitle}>
                {item.subtitle}
              </Text>

            </View>

            <View style={styles.dateBox}>

              <Text style={styles.date}>
                {item.date}
              </Text>

            </View>

          </TouchableOpacity>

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

    marginBottom:18,

  },

  title:{

    fontSize:18,

    fontWeight:"700",

    color:colors.text,

  },

  subtitle:{

    marginTop:4,

    fontSize:13,

    color:colors.textSecondary,

  },

  card:{

    flexDirection:"row",

    alignItems:"center",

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

  info:{

    flex:1,

  },

  eventTitle:{

    fontSize:15,

    fontWeight:"700",

    color:colors.text,

  },

  eventSubtitle:{

    marginTop:4,

    color:colors.textSecondary,

    fontSize:12,

  },

  dateBox:{

    backgroundColor:colors.surfaceAlt,

    paddingHorizontal:12,

    paddingVertical:8,

    borderRadius:14,

  },

  date:{

    color:colors.primaryText,

    fontWeight:"700",

    fontSize:12,

  },

});