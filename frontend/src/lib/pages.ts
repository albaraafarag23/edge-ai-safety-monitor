import { lazy, type ReactNode } from "react";

// Console pages load when they are first opened, so the product page (most visitors) downloads only itself.
const loaders: (() => Promise<unknown>)[] = [];
const page = <K extends string>(name: K, load: () => Promise<Record<K, () => ReactNode>>) => {
  loaders.push(load);
  return lazy(() => load().then((m) => ({ default: m[name] })));
};

export const Account = page("Account", () => import("../pages/Account"));
export const Analytics = page("Analytics", () => import("../pages/Analytics"));
export const Cameras = page("Cameras", () => import("../pages/Cameras"));
export const People = page("People", () => import("../pages/People"));
export const IncidentDetail = page("IncidentDetail", () => import("../pages/IncidentDetail"));
export const Incidents = page("Incidents", () => import("../pages/Incidents"));
export const Login = page("Login", () => import("../pages/Login"));
export const NotFound = page("NotFound", () => import("../pages/NotFound"));
export const Notifications = page("Notifications", () => import("../pages/Notifications"));
export const Overview = page("Overview", () => import("../pages/Overview"));
export const Rules = page("Rules", () => import("../pages/Rules"));
export const Users = page("Users", () => import("../pages/Users"));

/** Fetches every page's code ahead (the browser keeps it). A failed one is simply fetched again when it is opened. */
export const preloadPages = () => loaders.forEach((load) => load().catch(() => {}));
