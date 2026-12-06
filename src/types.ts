export type SystemMode =
  | 'FULL_AUTONOMY'
  | 'SAFE_MODE'
  | 'MAINTENANCE'
  | 'EMERGENCY_STOP';

export type ModelMode =
  | 'QUALITY_FIRST'
  | 'BALANCED'
  | 'COST_OPTIMIZED'
  | 'LOCAL_FIRST'
  | 'CLOUD_FIRST';

export type ClaudeMode = 'RESERVE' | 'BALANCED' | 'UNRESTRICTED';

export type Priority = 'P0' | 'P1' | 'P2' | 'P3';

export type TaskStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'paused'
  | 'cancelled'
  | 'awaiting_approval';

export type PermissionLevel = 'READ' | 'WRITE' | 'EXECUTE' | 'DELETE' | 'ADMIN';

export type Department =
  | 'Core'
  | 'Education'
  | 'GameDev'
  | 'Freelance'
  | 'YouTube'
  | 'Life'
  | 'Finance'
  | 'Wellbeing'
  | 'Decisions';

export interface StudioTask {
  id: number;
  request: string;
  department: Department;
  priority: Priority;
  status: TaskStatus;
  provider: string;
  model: string;
  sensitive: boolean;
  requiresClaudeApproval: boolean;
  attempts: number;
  costUsd: number;
  result: string | null;
  error: string | null;
  checkpoint: {
    step: string;
    fallbackChain: string[];
  };
  createdAt: string;
  updatedAt: string;
}

export interface AuditEntry {
  id: string;
  timestamp: string;
  actor: string;
  action: string;
  permission: PermissionLevel;
  outcome: 'allowed' | 'blocked' | 'queued';
  detail: string;
}

export interface ModelProvider {
  id: string;
  name: string;
  apiStyle: string;
  rpmLimit: number;
  rpdLimit: string;
  rpmUsed: number;
  rpdUsed: number;
  models: string[];
  noCardRequired: boolean;
  trainsOnPrompts: boolean;
  local: boolean;
  status: 'ready' | 'rate_limited' | 'unconfigured';
  notes: string;
  avgLatencyMs: number;
  successRate7d: number;
  competencies: string[];
}

export interface ResourceEntry {
  id: string;
  name: string;
  category: string;
  limits: string;
  term: string;
  cardRequired: string;
  paidRisk: string;
  status: 'unconfirmed' | 'active' | 'deferred';
  trialExpiresAt: string | null;
  nextCheck: string;
}

export interface AccountEntry {
  id: string;
  provider: string;
  accessType: string;
  authMethod: string;
  status: 'not_configured' | 'claimed_unverified' | 'verified';
  ownerAction: string;
}

export interface ArchitectureModule {
  index: number;
  name: string;
  modulePath: string;
  phase: string;
  status: 'ready' | 'partial' | 'planned';
}

export interface IntegrationRow {
  platform: string;
  officialPath: string;
  read: string;
  search: string;
  send: string;
  files: string;
  webhook: string;
  phase: string;
  constraints: string;
}

export interface RoadmapPhase {
  phase: string;
  title: string;
  scope: string;
  estimate: string;
  status: 'done' | 'in_progress' | 'planned';
  blocker: string;
}

export interface AcceptanceTest {
  id: string;
  name: string;
  phase: string;
  status: 'passed' | 'partial' | 'pending';
  notes: string;
}

export interface DocSummary {
  slug: string;
  filename: string;
  title: string;
  summary: string;
  content: string;
}

export interface DecAuditRecord {
  id: string;
  date: string;
  commit: string;
  title: string;
  category: 'upgrade' | 'core' | 'media' | 'router';
  verdict: 'fixed' | 'placebo_bug' | 'timeout_bug' | 'logic_bug' | 'verified_ok';
  finding: string;
  resolution: string;
}

export interface CodeMapEntry {
  path: string;
  lines: number;
  exports: string[];
  imports: string[];
  purpose: string;
}

export interface BugRecord {
  id: string;
  signature: string;
  area: string;
  severity: 'critical' | 'high' | 'medium';
  status: 'open' | 'fixed';
  title: string;
  detail: string;
  detectedAt: string;
  regressionVerified: boolean;
}

export interface UpgradeCycle {
  id: string;
  goal: string;
  createdAt: string;
  status: 'verified' | 'applied' | 'rolled_back' | 'rejected' | 'failed';
  antiPlaceboPassed: boolean;
  tscPassed: boolean;
  buildPassed: boolean;
  touchedFiles: string[];
  summary: string;
  diffPreview: string;
  canRollback: boolean;
}

export type ProjectKind = 'webapp' | 'website' | 'game2d' | 'game3d';

export interface ProjectFile {
  path: string;
  language: string;
  content: string;
}

export interface StudioProject {
  id: string;
  name: string;
  kind: ProjectKind;
  description: string;
  entryHtml: string;
  files: ProjectFile[];
  criticNotes: string[];
  generatedBy: string;
  updatedAt: string;
}

export interface VideoScene {
  title: string;
  narration: string;
  bgHex: string;
  accentHex: string;
  durationSec: number;
}

export interface Model3DPart {
  name: string;
  geometry: 'box' | 'sphere' | 'cylinder' | 'cone' | 'torus' | 'octahedron' | 'dodecahedron';
  args: number[];
  position: [number, number, number];
  rotation: [number, number, number];
  color: string;
  metalness: number;
  roughness: number;
  emissive?: string;
}

export interface Model3DSpec {
  id: string;
  name: string;
  description: string;
  parts: Model3DPart[];
  autoRotate: boolean;
}

export interface StudioState {
  systemMode: SystemMode;
  modelMode: ModelMode;
  claudeMode: ClaudeMode;
  parallelMaxSlots: number;
  monthlyBudgetUsd: number;
  perTaskBudgetUsd: number;
  spentUsd: number;
  ownerWhitelistCount: number;
  startedAt: string;
  aiConfigured: {
    gemini: boolean;
    groq: boolean;
    cerebras: boolean;
    openrouter: boolean;
    ollama: boolean;
  };
  tasks: StudioTask[];
  auditLog: AuditEntry[];
  providers: ModelProvider[];
  resources: ResourceEntry[];
  accounts: AccountEntry[];
  modules: ArchitectureModule[];
  integrations: IntegrationRow[];
  roadmap: RoadmapPhase[];
  acceptanceTests: AcceptanceTest[];
}

export interface CommandResult {
  reply: string;
  task?: StudioTask;
  state: StudioState;
}
