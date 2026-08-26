// src/components/Layout/Sidebar.jsx
import React from "react";
import { NavLink } from "react-router-dom";
import { useTranslation } from "react-i18next";
import useAuth from "../../hooks/useAuth";

const SidebarLink = ({ to, end = false, onNavigate, children }) => (
  <NavLink
    to={to}
    end={end}
    onClick={onNavigate}
    className={({ isActive }) =>
      [
        "block rounded-md px-3 py-2 text-sm font-medium transition-colors text-start",
        "hover:bg-primary/10",
        isActive ? "bg-primary/10 text-primary-700 font-semibold" : "text-slate-700",
      ].join(" ")
    }
  >
    {children}
  </NavLink>
);

const getNavItems = (role, t) => {
  const items = {
    student: [
      { to: "/student", end: true, label: t("nav.dashboard") },
      { to: "/student/courses", label: t("nav.myCourses") },
      { to: "/student/profile", label: t("nav.profile") },
    ],
    lecturer: [
      { to: "/lecturer", end: true, label: t("nav.dashboard") },
      { to: "/lecturer/courses", label: t("nav.myCourses") },
      { to: "/lecturer/profile", label: t("nav.profile") },
    ],
    admin: [
      { to: "/admin", end: true, label: t("nav.dashboard") },
      { to: "/admin/departments", label: t("nav.departments") },
      { to: "/admin/lecturers", label: t("nav.lecturers") },
      { to: "/admin/courses", label: t("nav.courses") },
      { to: "/admin/semesters", label: t("nav.semesters") },
      { to: "/admin/students", label: t("nav.students") },
      { to: "/admin/course-enrollments", label: t("nav.courseEnrollments") },
    ],
  };
  return items[role] || [];
};

/** Brand mark + role, shared by the desktop rail and the mobile drawer. */
export const SidebarBrand = ({ role }) => {
  const { t } = useTranslation();
  const roleLabel =
    role === "admin"
      ? t("roles.admin")
      : role === "lecturer"
      ? t("roles.lecturer")
      : t("roles.student");

  return (
    <div className="mb-6 flex items-center gap-3">
      <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary text-sm font-bold text-white shadow-sm">
        E
      </div>
      <div>
        <p className="text-sm font-semibold text-slate-800">{t("common.appName")}</p>
        <p className="text-[11px] text-slate-500">{roleLabel}</p>
      </div>
    </div>
  );
};

/** The role-appropriate navigation links (single source of truth). */
export const NavLinks = ({ role, onNavigate }) => {
  const { t } = useTranslation();
  const links = getNavItems(role, t);

  return (
    <nav aria-label="Main" className="space-y-1 text-sm">
      {links.map((link) => (
        <SidebarLink key={link.to} to={link.to} end={link.end} onNavigate={onNavigate}>
          {link.label}
        </SidebarLink>
      ))}
    </nav>
  );
};

/** Desktop rail. Hidden below md; the mobile drawer covers small screens. */
const Sidebar = () => {
  const { user } = useAuth();
  const role = user?.role || "student";

  return (
    <aside className="hidden h-screen w-64 flex-col border-e border-slate-200 bg-white/95 px-4 py-4 shadow-sm md:flex">
      <SidebarBrand role={role} />
      <NavLinks role={role} />
    </aside>
  );
};

export default Sidebar;

