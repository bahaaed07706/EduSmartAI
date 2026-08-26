import React from "react";
import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom";
import EarlyRiskExplanationCard from "./EarlyRiskExplanationCard";

describe("EarlyRiskExplanationCard", () => {
    test("renders signed contributions when sufficient evidence and explanation are present", () => {
        const mockData = {
            is_at_risk: false,
            risk_probability: 0.35,
            risk_level: "Low",
            cutoff_day: 42,
            has_sufficient_evidence: true,
            evidence_status: "sufficient",
            explanation_available: true,
            note: "Temporal early-risk prediction based on observable deliverables on or before day 42.",
            explanation: {
                baseline_probability: 0.4416,
                predicted_risk_probability: 0.35,
                reconstructed_probability: 0.35,
                reconciliation_residual: 0.0,
                top_contributions: [
                    {
                        feature_name: "submission_rate",
                        feature_label: "Censored Submission Rate",
                        feature_label_ar: "نسبة تسليم الواجبات المستحقة",
                        feature_value: 0.95,
                        contribution: -0.0652,
                        direction: "decreases_risk",
                        is_actionable: true,
                    },
                ],
            },
        };

        render(<EarlyRiskExplanationCard predictionData={mockData} />);

        expect(screen.getByText(/تنبؤ المخاطر الأكاديمية المبكرة/i)).toBeInTheDocument();
        expect(screen.getByText(/نسبة تسليم الواجبات المستحقة/i)).toBeInTheDocument();
        expect(screen.getByText(/قابل للتحسين/i)).toBeInTheDocument();
        expect(screen.getByText(/-6.5% مخاطر/i)).toBeInTheDocument();
    });

    test("suppresses contribution bars when evidence is insufficient", () => {
        const mockInsufficientData = {
            is_at_risk: false,
            risk_probability: 0.35,
            risk_level: "Low",
            cutoff_day: 14,
            has_sufficient_evidence: false,
            evidence_status: "insufficient_evidence",
            explanation_available: false,
            explanation: null,
            note: "No graded assessments were due on or before day 14.",
        };

        render(<EarlyRiskExplanationCard predictionData={mockInsufficientData} />);

        expect(screen.getByText(/تنبؤ المخاطر الأكاديمية المبكرة/i)).toBeInTheDocument();
        expect(screen.getByText(/تنبيه نقص الأدلة/i)).toBeInTheDocument();
        expect(screen.queryByText(/العوامل الأكثر تأثيراً/i)).not.toBeInTheDocument();
        expect(screen.queryByText(/قابل للتحسين/i)).not.toBeInTheDocument();
    });
});
