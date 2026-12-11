export type WorkMode = 'work' | 'code' | 'design';

export type ProjectGitSnapshot = {
  enabled: boolean;
  repo_root: string;
  initialized_by_jiuwenswarm: boolean;
  detected_at: number;
  status: 'disabled' | 'unknown' | 'ready' | 'not_git' | 'error' | string;
  branch: string;
  error: string;
  is_dirty: boolean;
};

export type ProjectDirectory = {
  directory_id: string;
  path: string;
  name: string;
  is_primary: boolean;
  available: boolean;
};

export type ProjectInfo = {
  project_id: string;
  name: string;
  project_dir: string;
  additional_dirs?: string[];
  directories?: ProjectDirectory[];
  pinned: boolean;
  pin_order: number;
  is_default: boolean;
  hidden?: boolean;
  work_mode: WorkMode;
  git: ProjectGitSnapshot;
  session_count: number;
  last_message_at: number | null;
  last_user_message_at: number | null;
  created_at: number;
  updated_at?: number;
  edit_revision?: string;
};

/** Older sessions may only carry a directory. It identifies a project only when the match is unique. */
export function findSessionProject(
  projects: ProjectInfo[],
  session: { project_id?: string | null; project_dir?: string | null; work_mode?: string | null },
): ProjectInfo | undefined {
  if (session.project_id) return projects.find((project) => project.project_id === session.project_id);
  const matches = projects.filter((project) =>
    project.project_dir === session.project_dir && (!session.work_mode || project.work_mode === session.work_mode),
  );
  return matches.length === 1 ? matches[0] : undefined;
}
