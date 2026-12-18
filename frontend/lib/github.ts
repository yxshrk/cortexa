import { apiJson } from "@/lib/api";

export type GitHubStatus = {
  configured: boolean;
  login: string | null;
  repos: { id: number; fullName: string; private: boolean }[];
  linkedRepo: string | null;
  installUrl: string | null;
};

// Installing the App sends the user to GitHub and back without our state, so
// remember which project they came from.
const PROJECT_KEY = "cortexa.github.project";

export function rememberProject(projectId: string) {
  sessionStorage.setItem(PROJECT_KEY, projectId);
}

export function rememberedProject(): string | null {
  return sessionStorage.getItem(PROJECT_KEY);
}

/** Leaves the page for GitHub's consent screen. */
export async function startGitHubConnect(projectId: string) {
  rememberProject(projectId);
  const { url } = await apiJson<{ url: string }>("/github/connect/start", {
    method: "POST",
    body: JSON.stringify({ projectId }),
  });
  window.location.assign(url);
}
