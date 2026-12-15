import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function EmployeeRecentAttendance({
  records = [],
  navigation,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <View>
          <Text style={styles.title}>
            Recent Attendance
          </Text>
          <Text style={styles.subtitle}>
            Last attendance activity
          </Text>
        </View>
        {navigation && (
          <TouchableOpacity accessibilityRole="button"
            style={{ flexDirection: "row", alignItems: "center" }}
            onPress={() => navigation.navigate("Attendance")}
          >
            <Text style={{ color: colors.primaryText, fontWeight: "700", fontSize: 13, marginRight: 2 }}>
              View All
            </Text>
            <Ionicons name="chevron-forward" size={16} color={colors.primaryText} />
          </TouchableOpacity>
        )}
      </View>

      {records.length === 0 ? (
        <View style={styles.empty}>
          <Ionicons
            name="calendar-outline"
            size={40}
            color={colors.borderStrong}
          />
          <Text style={styles.emptyTitle}>
            No Records Found
          </Text>
          <Text style={styles.emptySubtitle}>
            Attendance history will appear here.
          </Text>
        </View>
      ) : (
        records.map((item, index) => {
          const status =
            item.attendance_type ||
            (item.login_time ? "Present" : "Absent");

          // color: the status text; fill: the circle behind the white tick.
          const [color, fill] =
            status === "Present"
              ? [colors.successText, colors.success]
              : status === "Late"
              ? [colors.warningText, colors.warning]
              : [colors.dangerText, colors.danger];

          return (
            <TouchableOpacity accessibilityRole="button"
              key={index}
              activeOpacity={0.8}
              style={styles.item}
              onPress={() => navigation && navigation.navigate("Attendance")}
            >
              <View style={styles.left}>
                <View
                  style={[
                    styles.circle,
                    {
                      backgroundColor: fill,
                    },
                  ]}
                >
                  <Ionicons
                    name="checkmark"
                    size={14}
                    color={colors.onPrimary}
                  />
                </View>
                <View style={styles.info}>
                  <Text style={styles.date}>
                    {item.date}
                  </Text>

                  <Text style={[styles.status, { color }]}>
                    {status}
                  </Text>
                </View>

                <View style={styles.timeRow}>

                  <Ionicons
                    name="time-outline"
                    size={14}
                    color={colors.textSecondary}
                  />

                  <Text style={styles.time}>

                    {item.login_time
                      ? item.login_time.slice(0,5)
                      : "--:--"}

                    {"   "}

                    -

                    {"   "}

                    {item.logout_time
                      ? item.logout_time.slice(0,5)
                      : "--:--"}

                  </Text>

                </View>

              </View>
            </TouchableOpacity>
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
    marginBottom:20,
  },

  title:{
    fontSize:18,
    fontWeight:"700",
    color:colors.text,
  },

  subtitle:{
    marginTop:4,
    color:colors.textSecondary,
    fontSize:13,
  },

  empty:{
    alignItems:"center",
    paddingVertical:35,
  },

  emptyTitle:{
    marginTop:12,
    fontWeight:"700",
    color:colors.text,
    fontSize:15,
  },

  emptySubtitle:{
    marginTop:6,
    color:colors.textLight,
    fontSize:12,
  },

  item:{
    flexDirection:"row",
    marginBottom:18,
  },

  left:{
    width:28,
    alignItems:"center",
  },

  circle:{
    width:24,
    height:24,
    borderRadius:12,
    justifyContent:"center",
    alignItems:"center",
  },

  line:{
    flex:1,
    width:2,
    backgroundColor:colors.border,
    marginTop:2,
  },

  content:{
    flex:1,
    marginLeft:14,
    paddingBottom:12,
    borderBottomWidth:1,
    borderBottomColor:colors.divider,
  },

  topRow:{
    flexDirection:"row",
    justifyContent:"space-between",
    alignItems:"center",
  },

  date:{
    fontSize:15,
    fontWeight:"700",
    color:colors.text,
  },

  badge:{
    paddingHorizontal:10,
    paddingVertical:4,
    borderRadius:20,
  },

  badgeText:{
    color:colors.onPrimary,
    fontSize:11,
    fontWeight:"700",
  },

  timeRow:{
    flexDirection:"row",
    alignItems:"center",
    marginTop:10,
  },

  time:{
    marginLeft:6,
    fontSize:13,
    color:colors.textSecondary,
    fontWeight:"600",
  },

});