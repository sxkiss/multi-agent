import { computed, ref } from 'vue'

const CURRENT_MODEL_KEY = 'ai_current_model'

function createModelsTools(deps) {
  const { globalConfig, showModelPopover, apiGet } = deps

  const modelsList = ref([])
  const currentModel = ref(null)
  const toolsList = ref([])
  const selectedTools = ref([])
  const toolsLoading = ref(false)

  const modelOptions = computed(() => {
    const cfgList = (globalConfig.value.models || []).filter(Boolean)
    const provider = (modelsList.value || []).map(m => (typeof m === 'string' ? m : m?.id)).filter(Boolean)
    return [...new Set([...cfgList, ...provider])]
  })

  // 从后端配置校准当前模型：本地选择 > default_model > 列表第一个；本地选择已不在配置列表中则回退
  function applyConfiguredModel(cfg) {
    const list = Array.isArray(cfg?.models) ? cfg.models.filter(Boolean) : []
    if (!list.length) return
    const saved = localStorage.getItem(CURRENT_MODEL_KEY)
    const candidate =
      (saved && list.includes(saved) && saved) ||
      (cfg?.default_model && list.includes(cfg.default_model) && cfg.default_model) ||
      list[0]
    if (candidate) currentModel.value = candidate
  }

  function removeSelectedTool(id) {
    selectedTools.value = selectedTools.value.filter(t => t.id !== id)
  }

  function selectModel(model) {
    const id = typeof model === 'string' ? model : model?.id
    if (!id) return
    currentModel.value = id
    localStorage.setItem(CURRENT_MODEL_KEY, id)
    showModelPopover.value = false
  }

  function toggleToolSelection(tool) {
    const idx = selectedTools.value.findIndex(t => t.id === tool.id)
    if (idx >= 0) {
      selectedTools.value.splice(idx, 1)
    } else {
      selectedTools.value.push(tool)
    }
  }

  function batchToggleTools(enabled) {
    if (enabled) {
      selectedTools.value = toolsList.value.map(t => ({ id: t.id }))
    } else {
      selectedTools.value = []
    }
  }

  function openPlatformPanel() {
    window.open('/static/platform_panel.html', '_blank')
  }

  function openConnectorsPanel() {
    window.open('/connectors', '_blank')
  }

  // 更新全局配置并校准当前模型；当日额度变化时广播给侧栏
  function updateQuota() {
    apiGet('/api/config', (result) => {
      if (result.status && result.data) {
        const e = result.data
        globalConfig.value = {
          system_prompt: e.config?.system_prompt || '',
          api_base_url: e.config?.api_base_url || '',
          api_key: e.config?.api_key || '',
          api_key_set: e.config?.api_key_set === true,
          api_protocol: e.config?.api_protocol || 'responses',
          models: e.config?.models || [],
          embedding: {
            embedding_api_key: e.config?.embedding?.embedding_api_key || '',
            embedding_api_key_set: e.config?.embedding?.embedding_api_key_set === true,
            embedding_base_url: e.config?.embedding?.embedding_base_url || '',
            embedding_model_name: e.config?.embedding?.embedding_model_name || ''
          },
          rag: {
            sliding_window_size: e.config?.rag?.sliding_window_size || 10,
            rag_trigger_threshold: e.config?.rag?.rag_trigger_threshold || 3,
            rag_retrieval_count: e.config?.rag?.rag_retrieval_count || 10,
            rag_final_count: e.config?.rag?.rag_final_count || 5
          },
          context_window_kb: e.config?.context_window_kb || 512,
          workspace: e.config?.workspace || '',
          global_kb_agent_id: e.config?.global_kb_agent_id || 'ai-agent',
          mem0_api_url: e.config?.mem0_api_url || 'http://localhost:8000',
          use_global_rag: e.config?.use_global_rag === true || e.config?.use_global_rag === 'true',
          use_external_kb: e.config?.use_external_kb === true || e.config?.use_external_kb === 'true',
          agent: {
            max_tool_iterations: e.config?.agent?.max_tool_iterations || 10,
            temperature: e.config?.agent?.temperature ?? 1,
            top_p: e.config?.agent?.top_p ?? 1,
            max_retries: e.config?.agent?.max_retries ?? 5
          },
          default_headers: e.config?.default_headers || {},
          questions: e.questions || []
        }
        applyConfiguredModel(e.config)
        const dailyQuota = result.data.daily_quota
        if (dailyQuota) {
          const event = new CustomEvent('update-sidebar-info', { detail: { data: result.data } })
          window.dispatchEvent(event)
        }
      }
    })
  }

  return {
    modelsList,
    modelOptions,
    currentModel,
    toolsList,
    selectedTools,
    toolsLoading,
    applyConfiguredModel,
    removeSelectedTool,
    selectModel,
    toggleToolSelection,
    batchToggleTools,
    openPlatformPanel,
    openConnectorsPanel,
    updateQuota,
  }
}

export { createModelsTools }
