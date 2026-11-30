import { useEffect, useState } from 'react'
import { Sidebar, NavTab } from './components/Sidebar'
import { Header } from './components/Header'
import { CreateProjectModal } from './components/CreateProjectModal'
import { DashboardView } from './pages/DashboardView'
import { ProjectsView } from './pages/ProjectsView'
import { ServicesView } from './pages/ServicesView'
import { DeploymentsView } from './pages/DeploymentsView'
import { MonitoringView } from './pages/MonitoringView'
import { SettingsView } from './pages/SettingsView'

interface HealthResponse {
  status: string
  service: string
  cluster: string
}

export default function App() {
  const [currentTab, setCurrentTab] = useState<NavTab>('dashboard')
  const [backendHealthy, setBackendHealthy] = useState<boolean | null>(null)
  const [clusterName, setClusterName] = useState<string>('devops-platform')
  const [isNewProjectOpen, setIsNewProjectOpen] = useState<boolean>(false)

  useEffect(() => {
    fetch('/health')
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        return res.json()
      })
      .then((data: HealthResponse) => {
        setBackendHealthy(data.status === 'healthy')
        if (data.cluster) {
          setClusterName(data.cluster)
        }
      })
      .catch(() => {
        setBackendHealthy(false)
      })
  }, [])

  return (
    <div className="app-container">
      <Sidebar
        currentTab={currentTab}
        onSelectTab={(tab) => setCurrentTab(tab)}
        backendHealthy={backendHealthy}
      />

      <div className="main-wrapper">
        <Header currentTab={currentTab} backendHealthy={backendHealthy} />

        <main className="content-area">
          {currentTab === 'dashboard' && (
            <DashboardView
              backendHealthy={backendHealthy}
              clusterName={clusterName}
              onOpenNewProject={() => setIsNewProjectOpen(true)}
              onNavigateTab={(tab) => setCurrentTab(tab)}
            />
          )}

          {currentTab === 'projects' && (
            <ProjectsView onOpenNewProject={() => setIsNewProjectOpen(true)} />
          )}

          {currentTab === 'services' && <ServicesView />}

          {currentTab === 'deployments' && <DeploymentsView />}

          {currentTab === 'monitoring' && <MonitoringView />}

          {currentTab === 'settings' && <SettingsView />}
        </main>
      </div>

      <CreateProjectModal
        isOpen={isNewProjectOpen}
        onClose={() => setIsNewProjectOpen(false)}
      />
    </div>
  )
}
