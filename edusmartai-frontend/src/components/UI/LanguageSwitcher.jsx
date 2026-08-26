// src/components/UI/LanguageSwitcher.jsx
import React from "react";
import { useTranslation } from "react-i18next";
import { changeAppLanguage } from "../../i18n";

const LanguageSwitcher = ({ className = "", compact = false }) => {
  const { i18n } = useTranslation();
  const currentLang = i18n.language === "en" ? "en" : "ar";
  const targetLang = currentLang === "ar" ? "en" : "ar";
  const targetLabel = currentLang === "ar" ? "English" : "العربية";

  const handleToggle = () => {
    changeAppLanguage(targetLang);
  };

  return (
    <button
      onClick={handleToggle}
      type="button"
      aria-label={`Switch language to ${targetLabel}`}
      className={`inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 shadow-sm transition hover:bg-slate-50 hover:text-primary focus:outline-none focus:ring-2 focus:ring-primary/40 ${className}`}
    >
      <svg
        xmlns="http://www.w3.org/2000/svg"
        className="h-3.5 w-3.5 text-slate-500"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <circle cx="12" cy="12" r="10" />
        <line x1="2" y1="12" x2="22" y2="12" />
        <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z" />
      </svg>
      <span>{targetLabel}</span>
    </button>
  );
};

export default LanguageSwitcher;
