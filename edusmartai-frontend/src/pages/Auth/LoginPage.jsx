// src/pages/Auth/LoginPage.jsx
import React, { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import useAuth from "../../hooks/useAuth";
import Input from "../../components/UI/Input";
import Button from "../../components/UI/Button";
import LanguageSwitcher from "../../components/UI/LanguageSwitcher";

/**
 * Demo credentials shown on the login screen, sourced from build-time env vars.
 */
const DEMO_ACCOUNTS = [
  {
    roleKey: "roles.student",
    email: process.env.REACT_APP_DEMO_STUDENT_EMAIL,
    password: process.env.REACT_APP_DEMO_STUDENT_PASSWORD,
  },
  {
    roleKey: "roles.lecturer",
    email: process.env.REACT_APP_DEMO_LECTURER_EMAIL,
    password: process.env.REACT_APP_DEMO_LECTURER_PASSWORD,
  },
].filter((a) => a.email && a.password);

const LoginPage = () => {
  const { t } = useTranslation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [errors, setErrors] = useState({});
  const [serverError, setServerError] = useState("");
  const [loading, setLoading] = useState(false);

  const { login } = useAuth();
  const navigate = useNavigate();

  const validate = () => {
    const e = {};

    if (!email) {
      e.email = t("auth.emailRequired");
    } else if (!email.includes("@")) {
      e.email = t("auth.validEmailRequired");
    }

    if (!password) {
      e.password = t("auth.passwordRequired");
    }

    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setServerError("");

    if (!validate()) return;

    setLoading(true);
    try {
      const user = await login(email, password);

      // Redirect based on role
      if (user.role === "student") {
        navigate("/student");
      } else if (user.role === "lecturer") {
        navigate("/lecturer");
      } else if (user.role === "admin") {
        navigate("/admin");
      } else {
        navigate("/");
      }
    } catch (err) {
      console.error("Login error", err);
      const msg =
        err?.response?.data?.detail ||
        err?.response?.data?.message ||
        t("auth.loginFailed");
      setServerError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-gradient-to-br from-primary/10 to-slate-100 px-4">
      <div className="bg-white rounded-2xl shadow-xl p-8 w-full max-w-md border border-slate-100 relative">
        {/* Language Switcher in header corner */}
        <div className="absolute top-6 end-6">
          <LanguageSwitcher />
        </div>

        {/* Logo / Title */}
        <div className="flex items-center gap-3 mb-8">
          <div className="w-11 h-11 rounded-full bg-primary flex items-center justify-center text-white font-bold text-xl shadow-md">
            E
          </div>
          <div>
            <h1 className="text-2xl font-semibold tracking-tight text-slate-800">
              {t("common.appName")}
            </h1>
            <p className="text-xs text-slate-500">
              {t("common.portalSubtitle")}
            </p>
          </div>
        </div>

        {/* Login Form */}
        <form className="space-y-4" onSubmit={handleSubmit} noValidate>
          <Input
            label={t("auth.email")}
            type="email"
            placeholder={t("auth.emailPlaceholder")}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            error={errors.email}
            autoComplete="email"
            required
            aria-required="true"
          />

          <Input
            label={t("auth.password")}
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            error={errors.password}
            autoComplete="current-password"
            required
            aria-required="true"
          />

          {serverError && (
            <p
              role="alert"
              aria-live="polite"
              className="text-xs text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2 font-medium"
            >
              {serverError}
            </p>
          )}

          <Button type="submit" className="w-full" disabled={loading}>
            {loading ? t("auth.loggingIn") : t("auth.login")}
          </Button>

          <p className="text-[10px] text-slate-500 text-center mt-2">
            {t("auth.credentialsNote")}
          </p>
        </form>

        {DEMO_ACCOUNTS.length > 0 && (
          <div className="mt-6 p-3 bg-slate-50 rounded-lg border border-slate-100">
            <p className="text-xs font-medium text-slate-600 mb-2">
              {t("auth.demoAccountsTitle")}
            </p>
            <div className="text-[10px] text-slate-500 space-y-1">
              {DEMO_ACCOUNTS.map(({ roleKey, email, password }) => (
                <p key={email}>
                  <strong>{t(roleKey)}:</strong> {email} / {password}
                </p>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export default LoginPage;

