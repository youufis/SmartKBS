/** 插件导航可见性（主开关关闭时分区整体隐藏） */
import apiClient from './client'

export interface PluginNav { openmaic: boolean; deeptutor: boolean }

export const fetchPluginNav = async (): Promise<PluginNav> => {
  try {
    const { data } = await apiClient.get<PluginNav>('/api/plugins/state', { skipAuthHandler: true })
    return data
  } catch {
    return { openmaic: false, deeptutor: false }
  }
}
