import { useEffect, useState } from 'react'
import { Sidebar, NavTab } from './components/Sidebar'
import { Header } from './components/Header'
import { CreateProjectModal } from './components/CreateProjectModal'
import { ServiceFormModal } from './components/ServiceFormModal'
import { AuthModal } from './components/AuthModal'
import { AuthProvider, useAuth } from './context/AuthContext'
import { listProjectsApi } from './api/projects'
import { getClusterHealthApi } from './api/deployments'
import { getSystemInfoApi, type SystemInfoResponse } from './api/auth'
import { DashboardView } from './pages/DashboardView'
import { ProjectsView } from './pages/ProjectsView'
import { ServicesView } from './pages/ServicesView'
import { DeploymentsView } from './pages/DeploymentsView'
import { MonitoringView } from './pages/MonitoringView'
import { SettingsView } from './pages/SettingsView'
import { ClusterHealth, Project, Service } from './types'

interface HealthResponse {
  status: string
  service: string
  cluster: string
  environment?: string
  storage_path?: string
  database_engine?: string
}

function MainDashboard() {
  const { token, isAuthenticated } = useAuth()
  const [currentTab, setCurrentTab] = useState<NavTab>('dashboard')
  const [backendHealthy, setBackendHealthy] = useState<boolean | null>(null)
  const [backendInfo, setBackendInfo] = useState<SystemInfoResponse | null>(null)
  const [clusterHealth, setClusterHealth] = useState<ClusterHealth | null>(null)
  const [clusterName, setClusterName] = useState<string>('devops-platform')
  const [refreshKey, setRefreshKey] = useState<number>(0)

  const [isNewProjectOpen, setIsNewProjectOpen] = useState<boolean>(false)
  const [editingProject, setEditingProject] = useState<Project | null>(null)

  const [isServiceModalOpen, setIsServiceModalOpen] = useState<boolean>(false)
  const [editingService, setEditingService] = useState<Service | null>(null)
  const [defaultServiceProjectId, setDefaultServiceProjectId] = useState<number | null>(null)
  const [projectsForModal, setProjectsForModal] = useState<Project[]>([])

  const [isAuthModalOpen, setIsAuthModalOpen] = useState<boolean>(false)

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
  }, [refreshKey])

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjectsForModal([])
      setClusterHealth(null)
      setBackendInfo(null)
      return
    }
    let cancelled = false
    listProjectsApi(token)
      .then((data) => {
        if (!cancelled) setProjectsForModal(data)
      })
      .catch(() => {
        if (!cancelled) setProjectsForModal([])
      })

    getSystemInfoApi(token)
      .then((info) => {
        if (!cancelled) setBackendInfo(info)
      })
      .catch(() => {
        if (!cancelled) setBackendInfo(null)
      })

    getClusterHealthApi(token)
      .then((data) => {
        if (!cancelled) setClusterHealth(data)
      })
      .catch(() => {
        if (!cancelled) {
          setClusterHealth({
            cluster_name: clusterName,
            connected: false,
            node_ready: false,
            error: 'Cluster health probe request failed.',
          })
        }
      })

    return () => {
      cancelled = true
    }
  }, [isAuthenticated, token, refreshKey, clusterName])

  const triggerRefresh = () => setRefreshKey((prev) => prev + 1)

  const openCreateProject = () => {
    setEditingProject(null)
    setIsNewProjectOpen(true)
  }

  const openEditProject = (project: Project) => {
    setEditingProject(project)
    setIsNewProjectOpen(true)
  }

  const openCreateService = (projectId?: number) => {
    setEditingService(null)
    setDefaultServiceProjectId(projectId ?? null)
    setIsServiceModalOpen(true)
  }

  const openEditService = (service: Service) => {
    setEditingService(service)
    setDefaultServiceProjectId(service.project_id)
    setIsServiceModalOpen(true)
  }

  return (
    <div className="app-container">
      <Sidebar
        currentTab={currentTab}
        onSelectTab={(tab) => setCurrentTab(tab)}
        backendHealthy={backendHealthy}
        clusterHealth={clusterHealth}
        clusterName={clusterName}
      />

      <div className="main-wrapper">
        <Header
          currentTab={currentTab}
          backendHealthy={backendHealthy}
          clusterHealth={clusterHealth}
          clusterName={clusterName}
          onOpenAuthModal={() => setIsAuthModalOpen(true)}
        />

        <main className="content-area">
          {currentTab === 'dashboard' && (
            <DashboardView
              backendHealthy={backendHealthy}
              clusterHealth={clusterHealth}
              clusterName={clusterName}
              refreshKey={refreshKey}
              onOpenNewProject={openCreateProject}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onNavigateTab={(tab) => setCurrentTab(tab)}
              onRefresh={triggerRefresh}
            />
          )}

          {currentTab === 'projects' && (
            <ProjectsView
              refreshKey={refreshKey}
              onOpenNewProject={openCreateProject}
              onEditProject={openEditProject}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onRegisterServiceInProject={(projId) => {
                setCurrentTab('services')
                openCreateService(projId)
              }}
            />
          )}

          {currentTab === 'services' && (
            <ServicesView
              refreshKey={refreshKey}
              onOpenRegisterService={openCreateService}
              onEditService={openEditService}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onDataChanged={triggerRefresh}
            />
          )}

          {currentTab === 'deployments' && (
            <DeploymentsView
              refreshKey={refreshKey}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onDataChanged={triggerRefresh}
            />
          )}

          {currentTab === 'monitoring' && (
            <MonitoringView
              clusterHealth={clusterHealth}
              clusterName={clusterName}
              refreshKey={refreshKey}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onRefresh={triggerRefresh}
            />
          )}

          {currentTab === 'settings' && (
            <SettingsView
              clusterHealth={clusterHealth}
              clusterName={clusterName}
              environment={backendInfo?.environment}
              storagePath={backendInfo?.storage_path}
              databaseEngine={backendInfo?.database_engine}
            />
          )}
        </main>
      </div>

      <CreateProjectModal
        isOpen={isNewProjectOpen}
        editingProject={editingProject}
        onClose={() => {
          setIsNewProjectOpen(false)
          setEditingProject(null)
        }}
        onSuccess={triggerRefresh}
      />

      <ServiceFormModal
        isOpen={isServiceModalOpen}
        projects={projectsForModal}
        defaultProjectId={defaultServiceProjectId}
        editingService={editingService}
        onClose={() => {
          setIsServiceModalOpen(false)
          setEditingService(null)
        }}
        onSuccess={triggerRefresh}
      />

      <AuthModal
        isOpen={isAuthModalOpen}
        onClose={() => setIsAuthModalOpen(false)}
      />
    </div>
  )
}

export default function App() {
  return (
    <AuthProvider>
      <MainDashboard />
    </AuthProvider>
  )
}
