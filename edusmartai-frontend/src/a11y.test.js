import React from "react";
import { render, screen, fireEvent, act } from "@testing-library/react";
import EarlyRiskExplanationCard from "./components/UI/EarlyRiskExplanationCard";
import LanguageSwitcher from "./components/UI/LanguageSwitcher";
import Input from "./components/UI/Input";
import NotificationDropdown from "./components/Layout/NotificationDropdown";
import ChatbotWidget from "./components/Chatbot/ChatbotWidget";
import { changeAppLanguage } from "./i18n";

describe("A11Y-1 WCAG 2.2 AA Core Flow Hardening", () => {
  afterEach(async () => {
    await act(async () => {
      await changeAppLanguage("en");
    });
  });

  test("Input component establishes programmatic label association and error alert role", () => {
    render(
      <Input
        label="Student Email"
        type="email"
        id="test-email"
        error="Invalid email address format"
        required
        aria-required="true"
      />
    );

    const input = screen.getByLabelText(/Student Email/i);
    expect(input).toBeInTheDocument();
    expect(input).toHaveAttribute("id", "test-email");
    expect(input).toHaveAttribute("aria-required", "true");
    expect(input).toHaveAttribute("aria-invalid", "true");

    const errorAlert = screen.getByRole("alert");
    expect(errorAlert).toBeInTheDocument();
    expect(errorAlert).toHaveTextContent("Invalid email address format");
    expect(input).toHaveAttribute("aria-describedby", "test-email-error");
  });

  test("EarlyRiskExplanationCard provides non-color cues, progressbar roles and signed contribution descriptions", () => {
    const mockPrediction = {
      is_at_risk: true,
      risk_probability: 0.78,
      risk_level: "High",
      cutoff_day: 28,
      has_sufficient_evidence: true,
      explanation_available: true,
      note: "Standard 28-day window active.",
      explanation: {
        baseline_probability: 0.45,
        top_contributions: [
          {
            feature_name: "sum_click",
            feature_label: "LMS Activity (Clicks)",
            feature_label_ar: "نشاط المنصة (النقرات)",
            contribution: 0.22,
            direction: "increases_risk",
            is_actionable: true,
          },
          {
            feature_name: "score_tma",
            feature_label: "TMA Score",
            feature_label_ar: "درجة الواجبات",
            contribution: -0.15,
            direction: "decreases_risk",
            is_actionable: false,
          },
        ],
      },
    };

    render(<EarlyRiskExplanationCard predictionData={mockPrediction} />);

    // Region semantics
    const region = screen.getByRole("region", { name: /Early Academic Risk Prediction/i });
    expect(region).toBeInTheDocument();

    // Risk badge has text cue as well as icon
    expect(screen.getByText(/At-Risk/i)).toBeInTheDocument();
    expect(screen.getByText(/78.0%/i)).toBeInTheDocument();

    // Progressbars exist for visual indicators
    const progressBars = screen.getAllByRole("progressbar");
    expect(progressBars.length).toBe(2);

    // Contribution descriptions provide direction without color dependence
    expect(screen.getByText(/\+22\.0% risk/i)).toBeInTheDocument();
    expect(screen.getByText(/-15\.0% risk/i)).toBeInTheDocument();
  });

  test("EarlyRiskExplanationCard presents accessible alert for insufficient evidence", () => {
    const mockInsufficient = {
      is_at_risk: false,
      risk_probability: 0.2,
      risk_level: "Low",
      cutoff_day: 14,
      has_sufficient_evidence: false,
      explanation_available: false,
      note: "Student has fewer than 5 active days before day 14.",
    };

    render(<EarlyRiskExplanationCard predictionData={mockInsufficient} />);

    const alertBox = screen.getByRole("alert");
    expect(alertBox).toBeInTheDocument();
    expect(alertBox).toHaveTextContent(/Insufficient Evidence/i);
  });

  test("NotificationDropdown dialog closes upon Escape key press", () => {
    const onClose = jest.fn();
    render(
      <NotificationDropdown
        isOpen={true}
        onClose={onClose}
        notifications={[]}
        unreadCount={0}
      />
    );

    expect(screen.getByRole("region", { name: /Notifications/i })).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  test("ChatbotWidget open dialog has accessible name and closes on Escape", () => {
    render(<ChatbotWidget />);

    const openBtn = screen.getByRole("button", { name: /AI Assistant/i });
    fireEvent.click(openBtn);

    const dialog = screen.getByRole("dialog", { name: /AI Assistant/i });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveAttribute("aria-modal", "true");

    // Close via Escape
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("Language switcher updates HTML lang and dir attributes correctly in both directions", async () => {
    render(<LanguageSwitcher />);

    const switcher = screen.getByRole("button", { name: /Switch language/i });
    expect(switcher).toBeInTheDocument();

    // Default LTR
    await act(async () => {
      await changeAppLanguage("en");
    });
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");

    // Toggle to Arabic RTL
    await act(async () => {
      fireEvent.click(switcher);
    });
    expect(document.documentElement.lang).toBe("ar");
    expect(document.documentElement.dir).toBe("rtl");

    // Toggle back to English LTR
    await act(async () => {
      fireEvent.click(switcher);
    });
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
  });
});
