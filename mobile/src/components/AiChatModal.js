import React, { useMemo, useState } from "react";
import {
  View,
  Text,
  Modal,
  TouchableOpacity,
  StyleSheet,
  TextInput,
  ScrollView,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { fetchAiHelpdeskResponse } from "../api/client";
import { useTheme } from "../store/ThemeContext";

export default function AiChatModal({ visible, onClose }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [messages, setMessages] = useState([
    {
      id: "welcome",
      sender: "bot",
      text: "Hello! I am your AI HR Assistant. Ask me anything about company policies, leave rules, attendance, payslips, or performance reviews!",
    },
  ]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);

  const quickPrompts = [
    "How to apply for leave?",
    "Explain my salary breakdown",
    "What are company holiday rules?",
    "How to check-in using GPS?",
  ];

  const handleSend = async (textToSend) => {
    const text = textToSend || input.trim();
    if (!text) return;

    const userMsg = { id: Date.now().toString(), sender: "user", text };
    setMessages((prev) => [...prev, userMsg]);
    if (!textToSend) setInput("");
    setLoading(true);

    try {
      const res = await fetchAiHelpdeskResponse(text);
      // Backend shape is { ok, data: { answer, escalated, ticket_id, ... } }
      // (blueprints/ai_hrms.py's api_hr_helpdesk) -- res.data.response/reply
      // never existed, so this always fell through to the canned line below
      // regardless of whether the call actually succeeded.
      let botResponse =
        res?.data?.data?.answer ||
        "I'm here to assist you with HR policies, leave balances, and company guidelines. Please feel free to rephrase your query!";
      if (res?.data?.data?.escalated && res?.data?.data?.ticket_id) {
        botResponse += `\n\nThis has been escalated to HR Ticket #${res.data.data.ticket_id}.`;
      }
      setMessages((prev) => [
        ...prev,
        { id: (Date.now() + 1).toString(), sender: "bot", text: botResponse },
      ]);
    } catch {
      setMessages((prev) => [
        ...prev,
        {
          id: (Date.now() + 1).toString(),
          sender: "bot",
          text: "I am having trouble connecting to the AI Helpdesk server. Please ensure your backend service is reachable.",
        },
      ]);
    } finally {
      setLoading(false);
    }
  };

  return (
    <Modal visible={visible} animationType="slide" transparent>
      <View style={styles.overlay}>
        <KeyboardAvoidingView
          behavior={Platform.OS === "ios" ? "padding" : undefined}
          style={styles.modalContainer}
        >
          {/* Header */}
          <LinearGradient
            colors={colors.brandGradient}
            style={styles.header}
          >
            <View style={styles.headerLeft}>
              <View style={styles.botAvatar}>
                <Ionicons name="sparkles" size={18} color={colors.onBrand} />
              </View>
              <View style={{ marginLeft: 10 }}>
                <Text style={styles.headerTitle}>AI HR Assistant</Text>
                <Text style={styles.headerSubtitle}>24/7 Smart HR Helpdesk</Text>
              </View>
            </View>
            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" style={styles.closeBtn} onPress={onClose}>
              <Ionicons name="close" size={24} color={colors.onBrandMuted} />
            </TouchableOpacity>
          </LinearGradient>

          {/* Quick Prompts */}
          <View style={styles.promptsContainer}>
            <ScrollView horizontal showsHorizontalScrollIndicator={false}>
              {quickPrompts.map((prompt, idx) => (
                <TouchableOpacity accessibilityRole="button"
                  key={idx}
                  style={styles.promptChip}
                  onPress={() => handleSend(prompt)}
                >
                  <Ionicons name="flash-outline" size={12} color={colors.primaryText} style={{ marginRight: 4 }} />
                  <Text style={styles.promptText}>{prompt}</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>
          </View>

          {/* Messages */}
          <ScrollView
            style={styles.messagesList}
            contentContainerStyle={{ paddingVertical: 12, paddingHorizontal: 16 }}
          >
            {messages.map((item) => (
              <View
                key={item.id}
                style={[
                  styles.msgBubble,
                  item.sender === "user" ? styles.userBubble : styles.botBubble,
                ]}
              >
                <Text
                  style={[
                    styles.msgText,
                    item.sender === "user" ? styles.userMsgText : styles.botMsgText,
                  ]}
                >
                  {item.text}
                </Text>
              </View>
            ))}
            {loading && (
              <View style={[styles.msgBubble, styles.botBubble, { flexDirection: "row", alignItems: "center" }]}>
                <ActivityIndicator size="small" color={colors.primaryText} style={{ marginRight: 8 }} />
                <Text style={styles.botMsgText}>AI is thinking...</Text>
              </View>
            )}
          </ScrollView>

          {/* Input Footer */}
          <View style={styles.inputRow}>
            <TextInput
              style={styles.textInput}
              placeholder="Ask AI HR anything..."
              placeholderTextColor={colors.placeholder}
              value={input}
              onChangeText={setInput}
              onSubmitEditing={() => handleSend()}
            />
            <TouchableOpacity accessibilityRole="button"
              style={[styles.sendBtn, !input.trim() && { opacity: 0.5 }]}
              disabled={!input.trim() || loading}
              onPress={() => handleSend()}
            >
              <Ionicons name="send" size={18} color={colors.onPrimary} />
            </TouchableOpacity>
          </View>
        </KeyboardAvoidingView>
      </View>
    </Modal>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  overlay: {
    flex: 1,
    backgroundColor: colors.overlay,
    justifyContent: "flex-end",
  },
  modalContainer: {
    height: "82%",
    backgroundColor: colors.background,
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    overflow: "hidden",
  },
  header: {
    paddingHorizontal: 20,
    paddingVertical: 16,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  headerLeft: {
    flexDirection: "row",
    alignItems: "center",
  },
  botAvatar: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: "rgba(255, 255, 255, 0.18)",
    justifyContent: "center",
    alignItems: "center",
  },
  headerTitle: {
    fontSize: 14,
    fontWeight: "800",
    color: colors.onBrand,
  },
  headerSubtitle: {
    fontSize: 11,
    color: colors.onBrandMuted,
    marginTop: 1,
  },
  closeBtn: {
    padding: 6,
  },
  promptsContainer: {
    backgroundColor: colors.surface,
    paddingVertical: 10,
    paddingHorizontal: 12,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
  },
  promptChip: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.primaryLight,
    borderWidth: 1,
    borderColor: colors.border,
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 16,
    marginRight: 8,
  },
  promptText: {
    fontSize: 11,
    color: colors.primaryText,
    fontWeight: "600",
  },
  messagesList: {
    flex: 1,
  },
  msgBubble: {
    maxWidth: "82%",
    padding: 12,
    borderRadius: 16,
    marginBottom: 10,
  },
  userBubble: {
    alignSelf: "flex-end",
    backgroundColor: colors.primary,
    borderBottomRightRadius: 2,
  },
  botBubble: {
    alignSelf: "flex-start",
    backgroundColor: colors.surfaceAlt,
    borderBottomLeftRadius: 2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  msgText: {
    fontSize: 13,
    lineHeight: 18,
  },
  userMsgText: {
    color: colors.onPrimary,
    fontWeight: "500",
  },
  botMsgText: {
    color: colors.text,
    fontWeight: "400",
  },
  inputRow: {
    flexDirection: "row",
    alignItems: "center",
    padding: 12,
    backgroundColor: colors.surface,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
  textInput: {
    flex: 1,
    height: 44,
    backgroundColor: colors.inputBg,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    borderRadius: 22,
    paddingHorizontal: 16,
    fontSize: 13,
    color: colors.text,
    marginRight: 10,
  },
  sendBtn: {
    width: 44,
    height: 44,
    borderRadius: 22,
    backgroundColor: colors.primary,
    justifyContent: "center",
    alignItems: "center",
  },
});
