/**
 * AI 服务商预设（章节 / 术语表 / 摘要用）。
 *
 * ⚠️ 为什么还要有「刷新列表」按钮
 * ---------------------------------
 * 模型名是最容易过时的东西（几个月就换一批）。这里内置的清单只保证
 * "地址是对的、至少有一个能用的模型名"，**权威来源是服务商自己的
 * `GET /models`** —— 所以设置页有一个「获取模型列表」按钮，直接问服务商要。
 * 列表拉回来之后会与本文件合并显示，拉不到就用手填。
 *
 * 全部服务商都走 **OpenAI 兼容** 的 `POST {base}/chat/completions`，
 * 所以换供应商只需要换「地址 + 模型名 + Key」三件事。
 */
export interface AiPreset {
  id: string;
  name: string;
  /** 默认接口地址（OpenAI 兼容，末尾不带 /） */
  baseUrl: string;
  /** 内置候选模型（可能过时；点「获取模型列表」可拉到真实可用的） */
  models: string[];
  /** 备注（显示在界面上） */
  note?: string;
}

export const AI_PRESETS: AiPreset[] = [
  {
    id: "deepseek",
    name: "DeepSeek（官方，推荐）",
    baseUrl: "https://api.deepseek.com/v1",
    models: ["deepseek-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner"],
    note: "国内直接能用，便宜，中文好。",
  },
  {
    id: "openai",
    name: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    models: ["gpt-5", "gpt-5-mini"],
    note: "在国内一般需要代理才能用。",
  },
  {
    id: "anthropic",
    name: "Anthropic Claude",
    baseUrl: "https://api.anthropic.com/v1",
    models: ["claude-sonnet-5", "claude-opus-5", "claude-haiku-4-5-20251001"],
    note: "长内容理解好；在国内一般需要代理才能用。",
  },
  {
    id: "gemini",
    name: "Google Gemini",
    baseUrl: "https://generativelanguage.googleapis.com/v1beta/openai",
    models: ["gemini-2.5-pro", "gemini-2.5-flash"],
    note: "有免费额度；在国内一般需要代理才能用。",
  },
  {
    id: "qwen",
    name: "阿里云百炼（通义千问）",
    baseUrl: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    models: ["qwen-plus", "qwen-max", "qwen-turbo"],
    note: "国内直接能用，有免费额度，中文和专业词表现不错。",
  },
  {
    id: "zhipu",
    name: "智谱 GLM",
    baseUrl: "https://open.bigmodel.cn/api/paas/v4",
    models: ["glm-4.6", "glm-4-plus", "glm-4-flash"],
    note: "国内直接能用，部分模型有免费额度。",
  },
  {
    id: "moonshot",
    name: "月之暗面 Kimi",
    baseUrl: "https://api.moonshot.cn/v1",
    models: ["kimi-k2-0905-preview", "moonshot-v1-128k"],
    note: "国内直接能用，能读很长的内容，中文流畅。",
  },
  {
    id: "xai",
    name: "xAI Grok",
    baseUrl: "https://api.x.ai/v1",
    models: ["grok-4", "grok-4-fast"],
  },
  {
    id: "mistral",
    name: "Mistral",
    baseUrl: "https://api.mistral.ai/v1",
    models: ["mistral-large-latest", "mistral-small-latest"],
  },
  {
    id: "siliconflow",
    name: "硅基流动 SiliconFlow",
    baseUrl: "https://api.siliconflow.cn/v1",
    models: ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen3-235B-A22B"],
    note: "国内直接能用，一个 Key 就能用好几家的模型。",
  },
  {
    id: "ollama",
    name: "本地 Ollama（完全离线、不花钱）",
    baseUrl: "http://localhost:11434/v1",
    models: ["qwen3:14b", "llama3.1:8b"],
    note: "要先自己安装 Ollama 并下载好模型；API Key 随便填几个字就行。",
  },
  {
    id: "custom",
    name: "自定义（手动填地址与模型）",
    baseUrl: "",
    models: [],
    note: "接入列表里没有的服务：按它的说明填上接口地址和模型名。",
  },
];

export function presetById(id: string): AiPreset | undefined {
  return AI_PRESETS.find((p) => p.id === id);
}
