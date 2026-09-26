import type { Model } from './deck-types';

export type AssistantComputer = {
  machine: string;
  hostname: string;
  user: string;
  platform: string;
  architecture: string;
  home: string;
  workspace?: string | null;
  access: string;
  enabled: boolean;
};
export type TaskProject = {
  id: string;
  name: string;
  source: string;
  status: 'ready' | 'importing' | 'failed';
  error?: string;
  testCommand: string;
  kind?: 'coding' | 'assistant';
  computer?: AssistantComputer;
};
export type AgentStep = {
  id: string;
  title: string;
  goal: string;
  dependsOn: string[];
  status: string;
  model?: string;
  summary?: string;
  error?: string;
  startedAt?: number;
  completedAt?: number;
};
export type CodingTask = {
  id: string;
  projectId: string;
  title: string;
  prompt: string;
  coordinator: string;
  workers: string[];
  status: string;
  phase: string;
  preparation?: string;
  wakeSleeping?: boolean;
  createdAt: number;
  updatedAt: number;
  steps: AgentStep[];
  summary?: string;
  error?: string;
  review?: { approved: boolean; summary: string };
  test?: { command: string; exitCode: number; output: string };
  branch?: string;
  baseCommit?: string;
  resultCommit?: string;
  parentId?: string;
  kind?: 'coding' | 'assistant';
  computer?: AssistantComputer;
  historyLimited?: boolean;
  messages?: {
    id: string;
    role: 'user' | 'assistant';
    content: string;
    status: string;
    at: number;
  }[];
};
export type TaskEvent = {
  id: number;
  at: number;
  kind: string;
  step: string;
  message: string;
};
export type TaskIndex = {
  sleepingModels?: Model[];
  projects: TaskProject[];
  tasks: Pick<CodingTask, 'id' | 'title' | 'status' | 'kind'>[];
  defaults: { coordinator: string; workers: string[]; project?: string };
  runtime: {
    name: string;
    ready: boolean;
    detail: string;
    computer?: AssistantComputer;
  };
};
export type TaskDetail = {
  task: CodingTask;
  events: TaskEvent[];
  diff: string;
};
export const taskActive = (status: string) =>
  ['queued', 'running', 'stopping'].includes(status);
