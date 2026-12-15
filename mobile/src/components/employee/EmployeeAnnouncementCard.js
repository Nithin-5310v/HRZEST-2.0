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
        announcements.map((item, index) => {
          // API fields: title, content, priority, created_at (portal.py).
          const high = /^(high|urgent|critical)$/i.test(item.priority || "");
          const when = item.created_at ? new Date(String(item.created_at).replace(" ", "T")) : null;
          const dateText = when && !Number.isNaN(when.getTime())
            ? when.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })
            : "";
          return (
          <View
            key={item.id ?? index}
            style={styles.card}
          >

            <View
              style={[
                styles.iconBox,
                {
                  backgroundColor: item.bg || (high ? colors.redBg : colors.primaryLight),
                },
              ]}
            >

              <Ionicons
                name={item.icon || (high ? "alert-circle-outline" : "megaphone-outline")}
                size={22}
                color={item.color || (high ? colors.dangerText : colors.primaryText)}
              />

            </View>

            <View style={styles.content}>

              <Text style={styles.cardTitle}>
                {item.title}
              </Text>

              {item.content || item.message ? (
                <Text style={styles.cardMessage}>
                  {item.content || item.message}
                </Text>
              ) : null}

              {(item.priority || dateText) ? (
                <Text style={[styles.cardMessage, { marginTop: 4, fontSize: 11 }]}>
                  {[item.priority ? `${item.priority} priority` : "", dateText].filter(Boolean).join(" · ")}
                </Text>
              ) : null}

              {item.attachment_name ? (
                <Text style={[styles.cardMessage, { marginTop: 4, fontSize: 11 }]}>
                  📎 {item.attachment_name}
                </Text>
              ) : null}

            </View>

          </View>
          );
        })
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