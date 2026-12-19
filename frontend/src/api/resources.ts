/** 资源中心 API */
import apiClient from './client';
import type { ResourceFile, TreeNode } from '../types';

export async function listResources(): Promise<{ files: ResourceFile[]; html_dir: string }> {
  const { data } = await apiClient.get('/api/resources/list');
  return data;
}

export async function getResourceTree(): Promise<{ tree: TreeNode[]; root: string; truncated?: boolean }> {
  const { data } = await apiClient.get('/api/resources/tree');
  return data;
}

export async function uploadResource(files: FileList): Promise<{ message: string; uploaded: string[]; errors: string[] }> {
  const formData = new FormData();
  for (let i = 0; i < files.length; i++) {
    formData.append(`file${i}`, files[i]);
    formData.append(`path${i}`, '');
  }
  const { data } = await apiClient.post('/api/resources/upload', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return data;
}

/** 删除资源：默认进回收站（可还原），hard=true 才是彻底删除 */
export async function deleteResource(path: string, hard = false): Promise<string> {
  const { data } = await apiClient.delete('/api/resources/file', { params: { path, hard } });
  return data.message;
}

export async function createResourceDir(name: string, path = ''): Promise<{ message: string; path: string }> {
  const { data } = await apiClient.post('/api/resources/mkdir', { name, path });
  return data;
}

export interface ResourceUsage {
  used: number; used_str: string; file_count: number;
  quota: number; quota_str: string; max_upload_mb: number;
}

/** 资源占用 + 单文件上限：上传前预检用（不再等报错才知道 5MB/200MB 限制） */
export async function getResourceUsage(): Promise<ResourceUsage> {
  const { data } = await apiClient.get('/api/resources/usage');
  return data;
}

export interface TrashItem {
  id: number; rel_path: string; name: string;
  is_dir: 0 | 1; size: number; size_str: string; deleted_at: string;
  /** 来源目录：html=网页管理，downloads=文件中心（两者共用一个回收站） */
  scope: 'html' | 'downloads';
}

export async function listTrash(): Promise<{ items: TrashItem[]; count: number; total_str: string; retention_days: number }> {
  const { data } = await apiClient.get('/api/resources/trash');
  return data;
}

export async function restoreTrashItem(id: number): Promise<{ message: string; path: string }> {
  const { data } = await apiClient.post('/api/resources/trash/restore', { id });
  return data;
}

export async function purgeTrashItem(id: number): Promise<string> {
  const { data } = await apiClient.delete(`/api/resources/trash/${id}`);
  return data.message;
}

export async function emptyTrash(): Promise<{ message: string }> {
  const { data } = await apiClient.post('/api/resources/trash/empty');
  return data;
}

export interface BatchDeleteItem { path: string; ok: boolean; message?: string; error?: string }
export interface BatchDeleteResult { results: BatchDeleteItem[]; deleted: number; failed: number; reaped?: string }

export async function batchDeleteResources(paths: string[], hard = false): Promise<BatchDeleteResult> {
  const { data } = await apiClient.post('/api/resources/file/batch-delete', { paths, hard });
  return data;
}

export async function renameResource(path: string, new_name: string): Promise<string> {
  const { data } = await apiClient.put('/api/resources/rename', { path, new_name });
  return data.message;
}

// ── 资源分组 API ──

export interface ResourceGroup {
  id: number;
  group_name: string;
  sort_order: number;
  /** 已统一路径格式并剔除失效引用后的资源列表（与 file_count 口径一致） */
  files: string[];
  /** 后端返回的资源个数 = files.length */
  file_count?: number;
}

export async function listGroups(): Promise<{ groups: ResourceGroup[] }> {
  const { data } = await apiClient.get('/api/resources/groups');
  return data;
}

export async function createGroup(group_name: string): Promise<{ message: string; id: number }> {
  const { data } = await apiClient.post('/api/resources/groups', { group_name });
  return data;
}

export async function renameGroup(group_id: number, group_name: string): Promise<{ message: string; group_name: string }> {
  const { data } = await apiClient.put(`/api/resources/groups/${group_id}`, { group_name });
  return data;
}

export async function deleteGroup(group_id: number): Promise<{ message: string }> {
  const { data } = await apiClient.delete(`/api/resources/groups/${group_id}`);
  return data;
}

export async function addToGroup(group_id: number, file_path: string): Promise<{ message: string }> {
  const { data } = await apiClient.post(`/api/resources/groups/${group_id}/items`, { file_path });
  return data;
}

export async function removeFromGroup(group_id: number, file_path: string): Promise<{ message: string }> {
  const { data } = await apiClient.delete(`/api/resources/groups/${group_id}/items`, { data: { file_path } });
  return data;
}

/** 自动归类口径：内容小类 / 章节（第N章）/ 小节（N.M） */
export type AutoClassifyBy = 'subkind' | 'chapter' | 'section';

export interface AutoClassifyGroup {
  group_name: string;
  count: number;
  samples: string[];
  /** true = 已有同名分组，资源并入其中；false = 本次新建 */
  reused: boolean;
}

export interface AutoClassifyResult {
  by: AutoClassifyBy;
  apply: boolean;
  scanned: number;
  candidates: number;
  matched: number;
  unmatched: number;
  groups: AutoClassifyGroup[];
  added?: number;
  created_groups?: number;
  message?: string;
}

/** 自动归类「未分组」的资源：apply=false 只返回预览，true 才写库。 */
export async function autoClassify(by: AutoClassifyBy, apply = false): Promise<AutoClassifyResult> {
  const { data } = await apiClient.post('/api/resources/groups/auto-classify', { by, apply });
  return data;
}

/** 设置资源的内容类型；sub_kind 传空串 = 撤销标注、交回按文件名判断。 */
export async function setKindMark(
  file_path: string,
  sub_kind: string,
): Promise<{ message: string; file_path: string; sub_kind: string }> {
  const { data } = await apiClient.put('/api/resources/kind-mark', { file_path, sub_kind });
  return data;
}

export async function reorderGroups(group_ids: number[]): Promise<{ message: string }> {
  const { data } = await apiClient.put('/api/resources/groups/reorder', { group_ids });
  return data;
}

// ── AI 生成 HTML 资源 ──

export interface AiTheme {
  id: string;
  name: string;
  icon: string;
  desc: string;
}

export interface AiPreviewParams {
  type: 'animation' | 'quiz' | 'practice' | 'custom' | 'interactive';
  /** 呈现方式：canvas2d = 整页交给模型写（默认）；three = 3D 场景，整页由后端骨架拼装 */
  render_mode?: 'canvas2d' | 'three';
  /** 3D 场景形态，仅 render_mode='three' 有效（与 backend/prompts/three_recipes.py 同口径） */
  scene_recipe?: string;
  topic: string;
  subject?: string;
  grade?: string;
  custom_prompt?: string;
  theme?: string;  // 主题 ID
  experiment_params?: Record<string, string>;  // 实验参数
  enable_media?: boolean;  // 是否启用自动配图增强
  /** 题目数量（仅 quiz / practice 有效）；不传则按类型默认（练习 15 道、答题 10 道） */
  question_count?: number;
}

// 实验分类常量（覆盖全学科）
export const EXPERIMENT_CATEGORIES = [
  { value: 'algorithm', label: '🔬 算法与编程', desc: '排序搜索、数据结构、编程逻辑、编译原理等' },
  { value: 'math', label: '📐 数学', desc: '函数图像、几何证明、概率统计、微积分、线性代数等' },
  { value: 'physics', label: '⚡ 物理', desc: '力学、电磁学、光学、热力学、波动、量子物理等' },
  { value: 'chemistry', label: '🧪 化学', desc: '分子结构、化学反应、元素周期表、滴定实验、有机化学等' },
  { value: 'biology', label: '🧬 生物', desc: '细胞结构、遗传学、生态系统、人体解剖、进化论等' },
  { value: 'geography', label: '🌍 地理与天文', desc: '地图投影、气候模拟、地质构造、天文仿真、板块运动等' },
  { value: 'humanities', label: '🏛️ 人文与社会', desc: '历史年表、经济模型、语言语法、艺术配色、社会统计等' },
  { value: 'ai', label: '🤖 人工智能', desc: '神经网络可视化、CNN 卷积过程、图像分类、NLP 演示等' },
  { value: 'general', label: '🎯 通用交互', desc: '拖拽点击、数据图表联动、自定义仿真场景等' },
] as const;

export type ExperimentCategory = typeof EXPERIMENT_CATEGORIES[number]['value'];

// 3D 场景形态。**权威在 backend/prompts/three_recipes.py**，这里只是接口失败时的兜底清单，
// 两份不一致由 tests/test_three_generator.py 的 T9 直接判红。
export interface SceneRecipe {
  value: string;
  label: string;
  desc: string;
  /** 学科大类：下拉按它分组，而不是把 15 项平铺给老师翻 */
  group: string;
  subjects: string[];
}

export const SCENE_RECIPES_FALLBACK: SceneRecipe[] = [
  { value: 'geometry_section', label: '几何体与截面', desc: '柱/锥/台/球/多面体的结构、三视图、展开图、斜切截面', group: '数与形', subjects: ["数学", "通用技术", "物理"] },
  { value: 'molecule', label: '分子与晶体结构', desc: '球棍模型、空间构型、键角、晶胞', group: '物质与生命', subjects: ["化学", "生物"] },
  { value: 'astro', label: '天体与轨道', desc: '公转/自转、月相成因、四季、昼夜、轨道倾角', group: '地球与宇宙', subjects: ["地理", "物理", "科学"] },
  { value: 'data_structure', label: '数据结构与算法', desc: '排序过程、二叉树、栈与队列、图遍历的空间化演示（选择性必修1）', group: '信息与计算', subjects: ["信息科技", "信息技术"] },
  { value: 'network_topology', label: '网络拓扑与数据流动', desc: '总线型/环型/星型/树型/网状的连接方式与故障传播（选择性必修2 图1-13～1-16）', group: '信息与计算', subjects: ["信息科技", "信息技术"] },
  { value: 'print_3d', label: '三维建模与 3D 打印', desc: '模型 → STL → 切片 → 逐层堆积；层高、填充、支撑与打印可行性（选择性必修5 第六章）', group: '工程与制造', subjects: ["信息科技", "信息技术"] },
  { value: 'mechanism', label: '结构与机构', desc: '结构类型（实体/框架/壳体）、构件连接、连杆/齿轮/滑轮的传动（技术与设计1）', group: '工程与制造', subjects: ["通用技术"] },
  { value: 'math_field', label: '空间图形与三维函数', desc: '曲面 z=f(x,y)、旋转体、空间向量与坐标系、概率密度面、等高线', group: '数与形', subjects: ["数学", "物理", "科学"] },
  { value: 'apparatus_flow', label: '实验装置与工艺流程', desc: '装置装配顺序、光路、电路立体连线、工业流程线上物料的流向', group: '工程与制造', subjects: ["物理", "化学", "生物", "通用技术", "科学"] },
  { value: 'micro_bio', label: '细胞与微观结构', desc: '细胞器空间分布、DNA 双螺旋与复制、蛋白质折叠、组织层次', group: '物质与生命', subjects: ["生物", "科学", "化学"] },
  { value: 'human_body', label: '人体结构与运动', desc: '器官位置、骨骼与关节、肌肉协作、血液循环路径', group: '物质与生命', subjects: ["生物", "体育与健康", "科学"] },
  { value: 'terrain_geo', label: '地形、地质与圈层', desc: '等高线转三维地形、岩层与褶皱、板块俯冲、水循环、冰川与河流侵蚀', group: '地球与宇宙', subjects: ["地理", "科学", "历史"] },
  { value: 'artifact_building', label: '建筑、文物与器物复原', desc: '古建斗拱与榫卯、石窟与墓葬空间、器物三维复原与拆解、园林视线关系', group: '人文与空间', subjects: ["历史", "美术", "语文", "劳动", "道德与法治"] },
  { value: 'art_music', label: '造型、透视与声学', desc: '一点/两点透视与灭点、色彩立体构成、乐器发声结构、弦与空气柱的振动模态', group: '人文与空间', subjects: ["美术", "音乐", "舞蹈", "语文"] },
  { value: 'free', label: '自由 3D 主题', desc: '老师自定义的任意 3D 演示', group: '通用', subjects: [] }
];

/** 兼容旧引用名（弹窗里当初始值用） */
export const SCENE_RECIPES: SceneRecipe[] = SCENE_RECIPES_FALLBACK;

export interface ThreeRecipesResult {
  recipes: SceneRecipe[];
  /** 按已选学科排好的建议顺序（命中的在前，free 垫底） */
  suggest: string[];
}

/** 拉形态清单。subject 传了会顺带给出该学科的建议顺序。 */
export async function getThreeRecipes(subject?: string): Promise<ThreeRecipesResult> {
  const { data } = await apiClient.get<ThreeRecipesResult>('/api/resources/three-recipes', {
    params: subject ? { subject } : undefined,
  });
  return { recipes: data?.recipes?.length ? data.recipes : SCENE_RECIPES_FALLBACK, suggest: data?.suggest || [] };
}

export interface AiPreviewResult {
  html_content: string;
  suggested_name: string;
  type_label: string;
  db_saved?: number;  // AI 新题目入库数量
  db_warning?: string;  // 题目没解析出来/没入库时的提示（以前会静默成功）
  db_note?: string;     // 正常情况说明：题目全部复用现有题库，无需重复入库
}

export interface ThreeStats { three_total: number; marked_total: number; ratio: number; scope: 'all' | 'self' }

/** 3D 互动资源占比（管理员全站、其他人自己名下）。 */
export async function getThreeStats(): Promise<ThreeStats> {
  const { data } = await apiClient.get<ThreeStats>('/api/resources/three-stats');
  return data;
}

export async function getAiThemes(type: string): Promise<AiTheme[]> {
  const { data } = await apiClient.get('/api/resources/ai-themes', { params: { type } });
  return data.themes;
}

export async function aiSupplement(payload: { topic: string; subject?: string; type?: string }): Promise<{ text: string }> {
  const { data } = await apiClient.post('/api/resources/ai-supplement', payload);
  return data;
}

export async function aiPreviewHtml(params: AiPreviewParams): Promise<AiPreviewResult> {
  const { data } = await apiClient.post('/api/resources/ai-preview', params, {
    timeout: 300000,  // 5 分钟超时，AI 生成可能需要较长时间
  });
  return data;
}

// ── 异步生成（复杂资源） ──

export interface AsyncGenTask {
  task_id: string;
  message: string;
  poll_url: string;
}

export interface AsyncGenResult {
  task_id: string;
  description: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  result?: {
    saved?: {
      is_subdir?: boolean;
      dir_name?: string;
      main_entry?: string;
      url_path?: string;
      file_count?: number;
      file_name?: string;
    };
    error?: string;
    /** 3D 产物才有：render='three'，scene_mode 记录这次是代码模式还是场景描述模式产出的 */
    render?: string;
    scene_mode?: 'code' | 'json';
    /** 体检里「能用但有瑕疵」的提示（例如 JSON 被容错修复过），别静默丢掉 */
    warnings?: string[];
    question_count?: number;
    bank_used?: number;
    db_saved?: number;
    db_note?: string;
  };
  error?: string;
  created_at: number;
  completed_at?: number;
}

export async function aiGenerateAsync(params: AiPreviewParams): Promise<AsyncGenTask> {
  const { data } = await apiClient.post('/api/resources/ai-generate-async', params);
  return data;
}

export async function getAiTaskStatus(task_id: string): Promise<AsyncGenResult> {
  const { data } = await apiClient.get(`/api/resources/ai-task/${task_id}`);
  return data;
}

// ── 多文件保存 ──

export interface AiSaveMultiResult {
  message: string;
  is_subdir: boolean;
  dir_name?: string;
  main_entry?: string;
  url_path: string;
  file_count?: number;
  file_name?: string;
}

export async function aiSaveMultiHtml(
  ai_output: string,
  dir_name: string,
  html_content?: string,
): Promise<AiSaveMultiResult> {
  const { data } = await apiClient.post('/api/resources/ai-save-multi', {
    ai_output,
    dir_name,
    html_content,
  });
  return data;
}

export interface AiSaveResult {
  message: string;
  file_name: string;
  file_path: string;
  url_path: string;
  is_subdir?: boolean;
  dir_name?: string;
  main_entry?: string;
  file_count?: number;
}

export async function aiSaveHtml(html_content: string, filename: string): Promise<AiSaveResult> {
  const { data } = await apiClient.post('/api/resources/ai-save', { html_content, filename });
  return data;
}
