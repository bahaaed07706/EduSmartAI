// src/i18n/index.js
import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import enTranslations from "./locales/en.json";
import arTranslations from "./locales/ar.json";

export const LANGUAGE_STORAGE_KEY = "edusmart_language";

export const getSavedLanguage = () => {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      const saved = window.localStorage.getItem(LANGUAGE_STORAGE_KEY);
      if (saved === "en" || saved === "ar") {
        return saved;
      }
    }
  } catch (e) {
    // fallback
  }
  return "ar";
};

export const applyDocumentDirection = (lang) => {
  const isRtl = lang === "ar";
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.lang = lang;
    document.documentElement.dir = isRtl ? "rtl" : "ltr";
  }
};

const initialLanguage = getSavedLanguage();
applyDocumentDirection(initialLanguage);

i18n.use(initReactI18next).init({
  resources: {
    en: { translation: enTranslations },
    ar: { translation: arTranslations },
  },
  lng: initialLanguage,
  fallbackLng: "ar",
  interpolation: {
    escapeValue: false,
  },
});

export const changeAppLanguage = (lang) => {
  const targetLang = lang === "en" ? "en" : "ar";
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(LANGUAGE_STORAGE_KEY, targetLang);
    }
  } catch (e) {}
  applyDocumentDirection(targetLang);
  return i18n.changeLanguage(targetLang);
};

export default i18n;
