// src/components/UI/EarlyRiskExplanationCard.jsx
// Lightweight, native SVG signed feature contribution visualizer for Early-Risk Predictions (EXP-1)
import React from "react";
import { useTranslation } from "react-i18next";

const EarlyRiskExplanationCard = ({ predictionData }) => {
    const { i18n } = useTranslation();
    const isEn = i18n?.language === "en";

    if (!predictionData) return null;

    const {
        is_at_risk,
        risk_probability,
        risk_level,
        cutoff_day,
        has_sufficient_evidence,
        explanation_available,
        explanation,
        note,
    } = predictionData;

    const riskPercent = ((risk_probability || 0) * 100).toFixed(1);
    const isHighRisk = risk_level === "High" || risk_probability >= 0.7;
    const isMedRisk = risk_level === "Medium" || (risk_probability >= 0.4 && risk_probability < 0.7);

    const badgeColor = isHighRisk
        ? "bg-rose-100 text-rose-800 border-rose-200"
        : isMedRisk
        ? "bg-amber-100 text-amber-800 border-amber-200"
        : "bg-emerald-100 text-emerald-800 border-emerald-200";

    const topContributions = explanation?.top_contributions || [];
    const baselineProb = explanation?.baseline_probability != null
        ? (explanation.baseline_probability * 100).toFixed(1)
        : null;

    // Find maximum absolute contribution to scale bar lengths proportionally
    const maxAbsContrib = Math.max(
        0.01,
        ...topContributions.map((c) => Math.abs(c.contribution || 0))
    );

    return (
        <section
            aria-label={isEn ? "Early Academic Risk Prediction" : "تنبؤ المخاطر الأكاديمية المبكرة"}
            className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm space-y-4 text-slate-800"
        >
            {/* Header: Early Risk Status */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                <div>
                    <h3 className="text-base font-bold text-slate-900 flex items-center gap-2">
                        <span aria-hidden="true">🛡️</span>
                        <span>{isEn ? "Early Academic Risk Prediction" : "تنبؤ المخاطر الأكاديمية المبكرة"}</span>
                        <span className="text-xs font-medium text-slate-500 font-mono">(Cutoff Day T={cutoff_day})</span>
                    </h3>
                    <p className="text-xs text-slate-500 mt-0.5">
                        {isEn ? "Early Academic Risk Prediction & Decision-Path Explanations" : "تنبؤ المخاطر الأكاديمية والتفسيرات الإرشادية المبكرة"}
                    </p>
                </div>
                <div className="flex items-center gap-2">
                    <span className={`inline-flex items-center gap-1 px-3 py-1 rounded-full text-xs font-bold border ${badgeColor}`}>
                        <span aria-hidden="true">{is_at_risk ? "⚠️" : "✅"}</span>
                        <span>{is_at_risk ? (isEn ? "At-Risk" : "معرض للمخاطر") : (isEn ? "Normal" : "في المسار السليم")}</span>
                        <span aria-hidden="true">•</span>
                        <span>{riskPercent}%</span>
                    </span>
                </div>
            </div>

            {/* Note & Evidence Status Banner */}
            {note && (
                <div
                    role={has_sufficient_evidence ? "status" : "alert"}
                    className={`p-3 rounded-lg text-xs leading-relaxed ${
                        has_sufficient_evidence
                            ? "bg-slate-50 text-slate-700 border border-slate-200"
                            : "bg-amber-50 text-amber-800 border border-amber-200"
                    }`}
                >
                    <p className="font-semibold">
                        {has_sufficient_evidence
                            ? (isEn ? "📋 Evidence Status:" : "📋 حالة الأدلة:")
                            : (isEn ? "⚠️ Insufficient Evidence Warning:" : "⚠️ تنبيه نقص الأدلة:")}
                    </p>
                    <p className="mt-0.5">{note}</p>
                </div>
            )}

            {/* Feature Contributions Section */}
            {has_sufficient_evidence === true && explanation_available === true && explanation != null && topContributions.length > 0 ? (
                <div className="space-y-3">
                    <div className="flex items-center justify-between text-xs text-slate-600">
                        <span className="font-semibold text-slate-800">
                            {isEn ? "🔍 Top Contributing Factors in Prediction:" : "🔍 العوامل الأكثر تأثيراً في التنبؤ (Top Factors):"}
                        </span>
                        {baselineProb && (
                            <span className="text-[11px] text-slate-500 font-mono">
                                {isEn ? `Prior Baseline: ${baselineProb}%` : `خط الأساس (Prior): ${baselineProb}%`}
                            </span>
                        )}
                    </div>

                    <div className="space-y-2.5">
                        {topContributions.map((item, idx) => {
                            const contribVal = item.contribution || 0;
                            const contribPercent = (Math.abs(contribVal) * 100).toFixed(1);
                            const increasesRisk = item.direction === "increases_risk" || contribVal > 0;
                            const barWidth = Math.min(100, (Math.abs(contribVal) / maxAbsContrib) * 100);

                            const label = isEn
                                ? (item.feature_label || item.feature_label_ar)
                                : (item.feature_label_ar || item.feature_label);
                            const subLabel = isEn ? item.feature_name : item.feature_label;

                            const itemAria = `${label}: ${
                                increasesRisk
                                    ? (isEn ? `Increases risk by ${contribPercent}%` : `يزيد المخاطر بنسبة ${contribPercent}%`)
                                    : (isEn ? `Reduces risk by ${contribPercent}%` : `يقلل المخاطر بنسبة ${contribPercent}%`)
                            }`;

                            return (
                                <div
                                    key={idx}
                                    aria-label={itemAria}
                                    className="p-2.5 rounded-lg border border-slate-100 bg-slate-50/70 hover:bg-slate-50 transition-colors"
                                >
                                    <div className="flex items-center justify-between text-xs mb-1.5">
                                        <div className="flex items-center gap-1.5">
                                            <span
                                                aria-hidden="true"
                                                className={`inline-block w-2 h-2 rounded-full ${increasesRisk ? "bg-rose-500" : "bg-emerald-500"}`}
                                            />
                                            <span className="font-bold text-slate-800">{label}</span>
                                            {subLabel && subLabel !== label && (
                                                <span className="text-[10px] text-slate-500 font-mono">({subLabel})</span>
                                            )}
                                            {item.is_actionable && (
                                                <span className="px-1.5 py-0.5 rounded text-[9px] font-medium bg-blue-50 text-blue-700 border border-blue-200">
                                                    {isEn ? "Actionable" : "قابل للتحسين"}
                                                </span>
                                            )}
                                        </div>
                                        <span className={`font-mono font-bold text-xs ${increasesRisk ? "text-rose-600" : "text-emerald-600"}`}>
                                            {increasesRisk
                                                ? (isEn ? `+${contribPercent}% risk` : `+${contribPercent}% مخاطر`)
                                                : (isEn ? `-${contribPercent}% risk` : `-${contribPercent}% مخاطر`)}
                                        </span>
                                    </div>

                                    {/* Native Visual Bar */}
                                    <div
                                        role="progressbar"
                                        aria-valuenow={Math.round(barWidth)}
                                        aria-valuemin={0}
                                        aria-valuemax={100}
                                        aria-label={itemAria}
                                        className="w-full bg-slate-200 rounded-full h-2 overflow-hidden flex"
                                    >
                                        <div
                                            className={`h-full rounded-full transition-all ${
                                                increasesRisk
                                                    ? "bg-gradient-to-r from-rose-400 to-rose-600"
                                                    : "bg-gradient-to-r from-emerald-400 to-emerald-600"
                                            }`}
                                            style={{ width: `${barWidth}%` }}
                                        />
                                    </div>
                                </div>
                            );
                        })}
                    </div>

                    <div className="flex items-center justify-between text-[11px] text-slate-400 pt-1 border-t border-slate-100">
                        <span className="flex items-center gap-1">
                            <span aria-hidden="true" className="inline-block w-2 h-2 rounded-full bg-rose-500" /> {isEn ? "Increases risk (+)" : "يزيد المخاطر (+)"}
                            <span aria-hidden="true" className="inline-block w-2 h-2 rounded-full bg-emerald-500 ms-2" /> {isEn ? "Decreases risk (-)" : "يقلل المخاطر (-)"}
                        </span>
                        <span className="font-mono text-[10px]">Deterministic Tree Path Decomposition</span>
                    </div>
                </div>
            ) : null}
        </section>
    );
};

export default EarlyRiskExplanationCard;

