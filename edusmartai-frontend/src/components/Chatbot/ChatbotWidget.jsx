// src/components/Chatbot/ChatbotWidget.jsx
import React, { useState, useRef, useEffect } from "react";
import { useTranslation } from "react-i18next";
import ChatMessage from "./ChatMessage";
import Button from "../UI/Button";
import chatbotApi from "../../api/chatbotApi";

const getSuggestedActions = (t) => ({
  get_current_courses: {
    label: t("courses.myCourses"),
    prompt: "What courses am I taking this semester?",
  },
  get_all_grades: {
    label: t("courses.grades"),
    prompt: "Show all my grades",
  },
  get_attendance_overall: {
    label: t("chat.showAttendance"),
    prompt: "Show my attendance",
  },
  get_upcoming_assessments: {
    label: t("courses.quizzes"),
    prompt: "What upcoming assessments do I have?",
  },
  get_improvement_advice: {
    label: t("chat.helpImprove"),
    prompt: "Help me improve my performance",
  },
  get_evaluation_summary: {
    label: t("chat.showEvaluation"),
    prompt: "Show my evaluation",
  },
  get_quiz_attempts: {
    label: t("courses.quizzes"),
    prompt: "Show my quiz attempts",
  },
});

const createBotMessage = (text, chips = []) => ({
  id: `bot-${Date.now()}-${Math.random().toString(36).slice(2)}`,
  sender: "bot",
  text,
  chips, // [{ key, label }]
});

const createUserMessage = (text) => ({
  id: `user-${Date.now()}-${Math.random().toString(36).slice(2)}`,
  sender: "user",
  text,
});

const ChatbotWidget = () => {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);

  const [messages, setMessages] = useState([]);
  const [scenarioStep, setScenarioStep] = useState("q1"); // "q1" | "q2" | "done"
  const [assistantEnabled, setAssistantEnabled] = useState(false);

  const [input, setInput] = useState("");
  const [isSending, setIsSending] = useState(false);
  const [error, setError] = useState("");

  const messagesEndRef = useRef(null);
  const openButtonRef = useRef(null);

  // Escape key listener to close dialog
  useEffect(() => {
    if (!open) return;

    const handleKeyDown = (e) => {
      if (e.key === "Escape") {
        setOpen(false);
        if (openButtonRef.current) {
          openButtonRef.current.focus();
        }
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  // Init Q1 when widget mounts
  useEffect(() => {
    const initial = createBotMessage(
      t("chat.initialEvaluationPrompt")
    );
    setMessages([initial]);
    setScenarioStep("q1");
    setAssistantEnabled(false);
  }, [t]);

  // Auto scroll when messages change
  useEffect(() => {
    if (messagesEndRef.current) {
      messagesEndRef.current.scrollIntoView({ behavior: "smooth" });
    }
  }, [messages, isSending]);

  const buildChipsFromSuggested = (suggested) => {
    if (!suggested || !suggested.length) return [];
    const suggestedMap = getSuggestedActions(t);
    return suggested
      .map((actionKey) => {
        const config = suggestedMap[actionKey];
        if (!config) return null;
        return { key: actionKey, label: config.label || actionKey };
      })
      .filter(Boolean);
  };

  // Generic backend call
  const sendToBackend = async (text) => {
    setIsSending(true);
    setError("");

    const userMsg = createUserMessage(text);
    setMessages((prev) => [...prev, userMsg]);

    try {
      const res = await chatbotApi.query(text); // يستخدم /chatbot/query
      const chips = buildChipsFromSuggested(res.suggested_actions || []);
      const botMsg = createBotMessage(
        res.answer || t("common.success"),
        chips
      );
      setMessages((prev) => [...prev, botMsg]);
    } catch (err) {
      console.error("Chatbot error:", err);
      const fallback = createBotMessage(
        t("chat.errorContact")
      );
      setMessages((prev) => [...prev, fallback]);
      setError(t("chat.errorContact"));
    } finally {
      setIsSending(false);
    }
  };

  // Q1: "Would you like to see your evaluation? (Yes / No)"
  const handleQ1Answer = async (answer) => {
    if (isSending) return;

    const userMsg = createUserMessage(answer);
    setMessages((prev) => [...prev, userMsg]);

    if (answer.toLowerCase() === "yes" || answer.includes("نعم")) {
      await sendToBackend("Show my evaluation");
      const followUp = createBotMessage(
        "Would you like advice to improve your performance? (Yes / No)"
      );
      setMessages((prev) => [...prev, followUp]);
      setScenarioStep("q2");
    } else {
      const botMsg = createBotMessage(
        "No problem. How else can I help you today?"
      );
      setMessages((prev) => [...prev, botMsg]);
      setScenarioStep("done");
      setAssistantEnabled(true);
    }
  };

  // Q2: "Would you like me to help you improve yourself? (Yes / No)"
  const handleQ2Answer = async (answer) => {
    if (isSending) return;

    const userMsg = createUserMessage(answer);
    setMessages((prev) => [...prev, userMsg]);

    if (answer.toLowerCase() === "yes" || answer.includes("نعم")) {
      await sendToBackend("Help me improve my performance");
      setScenarioStep("done");
      setAssistantEnabled(true);
    } else {
      const botMsg = createBotMessage(
        "Sure! Ask me any question about your courses or study tips."
      );
      setMessages((prev) => [...prev, botMsg]);
      setScenarioStep("done");
      setAssistantEnabled(true);
    }
  };

  // Assistant free text
  const handleSend = async () => {
    const trimmed = input.trim();
    if (!trimmed || isSending) return;
    setInput("");
    await sendToBackend(trimmed);
  };

  const handleInputKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  // Chips under messages (suggested_actions)
  const handleChipClick = async (actionKey) => {
    if (isSending) return;
    const suggestedMap = getSuggestedActions(t);
    const config = suggestedMap[actionKey];
    const prompt = config?.prompt || actionKey;
    await sendToBackend(prompt);
    setScenarioStep("done");
    setAssistantEnabled(true);
  };

  const toggleOpen = () => {
    setOpen((prev) => !prev);
    if (!open) {
      setIsFullscreen(false);
    }
  };

  const toggleFullscreen = () => {
    setIsFullscreen((prev) => !prev);
  };

  const showQ1Buttons = scenarioStep === "q1";
  const showQ2Buttons = scenarioStep === "q2";
  const inputDisabled = !assistantEnabled || isSending;

  // Layout
  const outerContainerClass = isFullscreen
    ? "fixed inset-0 z-50 flex items-center justify-center bg-black/60"
    : "fixed bottom-24 end-4 z-40";

  const innerContainerClass = isFullscreen
    ? "w-full h-full md:h-[90vh] md:max-w-4xl bg-[#343541] text-[#ECECF1] rounded-none md:rounded-3xl shadow-2xl flex flex-col overflow-hidden border border-[#3f4147]"
    : "w-[26rem] h-[32rem] bg-[#343541] text-[#ECECF1] rounded-2xl shadow-2xl flex flex-col overflow-hidden border border-[#3f4147]";

  return (
    <>
      {/* Floating open button */}
      {!open && (
        <button
          ref={openButtonRef}
          className="fixed bottom-4 end-4 z-40 w-14 h-14 rounded-full bg-[#10a37f] text-white shadow-xl flex items-center justify-center text-2xl hover:scale-105 transition-transform focus:outline-none focus:ring-4 focus:ring-[#10a37f]/40"
          onClick={toggleOpen}
          aria-label={t("chat.assistantTitle")}
        >
          💬
        </button>
      )}

      {open && (
        <div className={outerContainerClass}>
          <div
            role="dialog"
            aria-modal="true"
            aria-label={t("chat.assistantTitle")}
            className={innerContainerClass}
          >
            {/* Header */}
            <div className="px-4 py-3 border-b border-[#3f4147] bg-[#202123] flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div aria-hidden="true" className="w-8 h-8 rounded-full bg-[#10a37f] flex items-center justify-center text-sm font-semibold text-white">
                  AI
                </div>
                <div>
                  <h2 className="text-sm font-semibold">{t("chat.assistantTitle")}</h2>
                  <p className="text-[11px] text-[#9ca3af]">
                    {t("chat.courseScoped")}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <div className="flex items-center gap-1 text-[11px] text-[#9ca3af] me-1">
                  <span aria-hidden="true" className="w-2 h-2 rounded-full bg-[#10a37f] animate-pulse" />
                  <span>{isSending ? t("common.loading") : t("common.active")}</span>
                </div>
                <button
                  type="button"
                  onClick={toggleFullscreen}
                  aria-label={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
                  className="w-8 h-8 rounded-lg border border-[#3f4147] bg-[#343541] text-[#e5e7eb] hover:bg-[#40414f] hover:text-white flex items-center justify-center text-xs focus:outline-none focus:ring-1 focus:ring-[#10a37f]"
                  title={isFullscreen ? "Exit fullscreen" : "Fullscreen"}
                >
                  {isFullscreen ? "🗗" : "⛶"}
                </button>
                <button
                  type="button"
                  onClick={toggleOpen}
                  aria-label={t("common.close")}
                  className="w-8 h-8 rounded-lg border border-[#3f4147] bg-[#343541] text-[#e5e7eb] hover:bg-[#40414f] hover:text-white flex items-center justify-center text-sm focus:outline-none focus:ring-1 focus:ring-[#10a37f]"
                  title={t("common.close")}
                >
                  ×
                </button>
              </div>
            </div>

            {/* Messages area */}
            <div
              role="log"
              aria-live="polite"
              aria-label={t("chat.assistantTitle")}
              className="flex-1 overflow-y-auto px-4 py-3 bg-[#343541]"
            >
              {messages.map((m) => (
                <ChatMessage
                  key={m.id}
                  from={m.sender}
                  text={m.text}
                  chips={m.chips}
                  onChipClick={handleChipClick}
                />
              ))}

              {error && (
                <div className="mt-2 text-xs text-red-400 bg-red-500/10 border border-red-500/40 rounded-md px-3 py-2">
                  {error}
                </div>
              )}

              {isSending && (
                <div className="text-xs text-[#9ca3af] mt-2 flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#10a37f] animate-pulse" />
                  <span>{t("chat.assistantTyping")}</span>
                </div>
              )}

              <div ref={messagesEndRef} />
            </div>

            {/* Footer */}
            <div className="px-4 pt-2 pb-4 border-t border-[#3f4147] bg-[#343541]">
              {(showQ1Buttons || showQ2Buttons) && (
                <div className="flex justify-between mb-3 gap-2">
                  {showQ1Buttons && (
                    <>
                      <Button
                        type="button"
                        onClick={() => handleQ1Answer("Yes")}
                        disabled={isSending}
                      >
                        {t("common.yes")}
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => handleQ1Answer("No")}
                        disabled={isSending}
                      >
                        {t("common.no")}
                      </Button>
                    </>
                  )}
                  {showQ2Buttons && (
                    <>
                      <Button
                        type="button"
                        onClick={() => handleQ2Answer("Yes")}
                        disabled={isSending}
                      >
                        {t("common.yes")}
                      </Button>
                      <Button
                        type="button"
                        variant="secondary"
                        onClick={() => handleQ2Answer("No")}
                        disabled={isSending}
                      >
                        {t("common.no")}
                      </Button>
                    </>
                  )}
                </div>
              )}

              {/* Input row */}
              <div className="flex gap-2 mb-2">
                <input
                  className="flex-1 text-sm px-3 py-2 rounded-xl border border-[#3f4147] bg-[#40414f] text-[#ECECF1] placeholder-[#9ca3af] focus:outline-none focus:ring-2 focus:ring-[#10a37f]/60"
                  aria-label={
                    assistantEnabled
                      ? t("chat.askAssistant")
                      : t("chat.answerStart")
                  }
                  placeholder={
                    assistantEnabled
                      ? t("chat.askAssistant")
                      : t("chat.answerStart")
                  }
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleInputKeyDown}
                  disabled={inputDisabled}
                />
                <Button
                  type="button"
                  onClick={handleSend}
                  disabled={inputDisabled || !input.trim()}
                  aria-label={t("chat.send")}
                >
                  {t("chat.send")}
                </Button>
              </div>

              {assistantEnabled && (
                <div className="flex flex-wrap gap-2 mt-1 text-[11px]">
                  <button
                    type="button"
                    className="px-2 py-1 rounded-full border border-white/10 bg-white/5 text-[#e5e7eb] hover:bg-white/10"
                    onClick={() => sendToBackend("Show my evaluation")}
                  >
                    {t("chat.showEvaluation")}
                  </button>
                  <button
                    type="button"
                    className="px-2 py-1 rounded-full border border-white/10 bg-white/5 text-[#e5e7eb] hover:bg-white/10"
                    onClick={() =>
                      sendToBackend("Help me improve my performance")
                    }
                  >
                    {t("chat.helpImprove")}
                  </button>
                  <button
                    type="button"
                    className="px-2 py-1 rounded-full border border-white/10 bg-white/5 text-[#e5e7eb] hover:bg-white/10"
                    onClick={() => sendToBackend("Show my attendance")}
                  >
                    {t("chat.showAttendance")}
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
};

export default ChatbotWidget;
