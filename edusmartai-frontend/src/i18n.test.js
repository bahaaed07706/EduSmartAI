// src/i18n.test.js
import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import "@testing-library/jest-dom";
import i18n, {
  changeAppLanguage,
  getSavedLanguage,
  applyDocumentDirection,
  LANGUAGE_STORAGE_KEY,
} from "./i18n";
import LanguageSwitcher from "./components/UI/LanguageSwitcher";

describe("i18n Central Configuration & Language Switching", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  test("persists language selection in localStorage", () => {
    changeAppLanguage("en");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("en");
    expect(getSavedLanguage()).toBe("en");

    changeAppLanguage("ar");
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("ar");
    expect(getSavedLanguage()).toBe("ar");
  });

  test("updates document.documentElement lang and dir attributes correctly for LTR and RTL", () => {
    applyDocumentDirection("ar");
    expect(document.documentElement.lang).toBe("ar");
    expect(document.documentElement.dir).toBe("rtl");

    applyDocumentDirection("en");
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
  });

  test("LanguageSwitcher component toggles language and updates UI direction", () => {
    changeAppLanguage("ar");
    render(<LanguageSwitcher />);

    // In Arabic, switcher button offers toggle to English
    const button = screen.getByRole("button", { name: /switch language to english/i });
    expect(button).toBeInTheDocument();
    expect(screen.getByText("English")).toBeInTheDocument();

    fireEvent.click(button);
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
  });

  test("translates Student core workflow keys in Arabic and English", () => {
    changeAppLanguage("en");
    expect(i18n.t("student.dashboardTitle")).toBe("Student Academic Dashboard");
    expect(i18n.t("student.currentGpa")).toBe("Current GPA");
    expect(i18n.t("student.activeCourses")).toBe("Active Courses");
    expect(i18n.t("student.previewTitle")).toBe("My Courses (preview)");
    expect(i18n.t("student.interventionsTitle")).toBe("Academic Interventions & Guidance");

    changeAppLanguage("ar");
    expect(i18n.t("student.dashboardTitle")).toBe("لوحة المتابعة الأكاديمية للطالب");
    expect(i18n.t("student.currentGpa")).toBe("المعدل التراكمي الحالي");
    expect(i18n.t("student.activeCourses")).toBe("المقررات النشطة");
    expect(i18n.t("student.previewTitle")).toBe("مقرراتي الدراسية (معاينة)");
    expect(i18n.t("student.interventionsTitle")).toBe("توجيهات ومتابعة التدخل الأكاديمي");
  });

  test("translates Lecturer core workflow keys in Arabic and English", () => {
    changeAppLanguage("en");
    expect(i18n.t("lecturer.welcomeBack")).toBe("Welcome back");
    expect(i18n.t("lecturer.totalCourses")).toBe("Total Courses");
    expect(i18n.t("lecturer.coursesThisSemester")).toBe("Courses this Semester");
    expect(i18n.t("lecturer.earlyRiskSection")).toBe("Early Risk Prediction & Explanations");
    expect(i18n.t("lecturer.interventionsSection")).toBe("Academic Interventions & Follow-up");
    expect(i18n.t("lecturer.types.academic_support")).toBe("Academic Support & Tutoring");

    changeAppLanguage("ar");
    expect(i18n.t("lecturer.welcomeBack")).toBe("مرحباً بك مجدداً");
    expect(i18n.t("lecturer.totalCourses")).toBe("إجمالي المقررات");
    expect(i18n.t("lecturer.coursesThisSemester")).toBe("مقررات هذا الفصل");
    expect(i18n.t("lecturer.earlyRiskSection")).toBe("التنبؤ بالمخاطر المبكرة وتفسير النموذج");
    expect(i18n.t("lecturer.interventionsSection")).toBe("إجراءات التدخل والمتابعة الأكاديمية");
    expect(i18n.t("lecturer.types.academic_support")).toBe("دعم أكاديمي مباشر");
  });

  test("translates Admin core workflow keys in Arabic and English", () => {
    changeAppLanguage("en");
    expect(i18n.t("admin.dashboardTitle")).toBe("Admin Dashboard");
    expect(i18n.t("admin.systemOverview")).toBe("System overview");
    expect(i18n.t("admin.manageStudents")).toBe("Manage Students");
    expect(i18n.t("admin.manageCourses")).toBe("Manage Courses");

    changeAppLanguage("ar");
    expect(i18n.t("admin.dashboardTitle")).toBe("لوحة إدارة النظام");
    expect(i18n.t("admin.systemOverview")).toBe("نظرة عامة على النظام");
    expect(i18n.t("admin.manageStudents")).toBe("إدارة الطلاب");
    expect(i18n.t("admin.manageCourses")).toBe("إدارة المقررات");
  });

  test("translates Chatbot / RAG workflow keys in Arabic and English", () => {
    changeAppLanguage("en");
    expect(i18n.t("chat.assistantTitle")).toBe("Academic AI Assistant");
    expect(i18n.t("chat.courseScoped")).toBe("Course-scoped Grounded Answers");
    expect(i18n.t("chat.initialEvaluationPrompt")).toContain("Hi! Would you like to see your evaluation");
    expect(i18n.t("chat.send")).toBe("Send");

    changeAppLanguage("ar");
    expect(i18n.t("chat.assistantTitle")).toBe("المساعد الأكاديمي الذكي");
    expect(i18n.t("chat.courseScoped")).toBe("إجابات موثقة مقتصرة على محتوى المقرر");
    expect(i18n.t("chat.initialEvaluationPrompt")).toContain("مرحباً! هل ترغب في الاطلاع على تقييمك");
    expect(i18n.t("chat.send")).toBe("إرسال");
  });
});
