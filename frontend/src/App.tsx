import { useEffect, useState } from 'react'
import { Sidebar, NavTab } from './components/Sidebar'
import { Header } from './components/Header'
import { CreateProjectModal } from './components/CreateProjectModal'
import { ServiceFormModal } from './components/ServiceFormModal'
import { AuthModal } from './components/AuthModal'
import { AuthProvider, useAuth } from './context/AuthContext'
import { listProjectsApi } from './api/projects'
import { DashboardView } from './pages/DashboardView'
import { ProjectsView } from './pages/ProjectsView'
import { ServicesView } from './pages/ServicesView'
import { DeploymentsView } from './pages/DeploymentsView'
import { MonitoringView } from './pages/MonitoringView'
import { SettingsView } from './pages/SettingsView'
import { Project, Service } from './types'

interface HealthResponse {
  status: string
  service: string
  cluster: string
}

function MainDashboard() {
  const { token, isAuthenticated } = useAuth()
  const [currentTab, setCurrentTab] = useState<NavTab>('dashboard')
  const [backendHealthy, setBackendHealthy] = useState<boolean | null>(null)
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
  }, [])

  useEffect(() => {
    if (!isAuthenticated || !token) {
      setProjectsForModal([])
      return
    }
    listProjectsApi(token)
      .then((data) => setProjectsForModal(data))
      .catch(() => setProjectsForModal([]))
  }, [isAuthenticated, token, refreshKey])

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
      />

      <div className="main-wrapper">
        <Header
          currentTab={currentTab}
          backendHealthy={backendHealthy}
          onOpenAuthModal={() => setIsAuthModalOpen(true)}
        />

        <main className="content-area">
          {currentTab === 'dashboard' && (
            <DashboardView
              backendHealthy={backendHealthy}
              clusterName={clusterName}
              refreshKey={refreshKey}
              onOpenNewProject={openCreateProject}
              onOpenAuthModal={() => setIsAuthModalOpen(true)}
              onNavigateTab={(tab) => setCurrentTab(tab)}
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

          {currentTab === 'deployments' && <DeploymentsView />}

          {currentTab === 'monitoring' && <MonitoringView />}

          {currentTab === 'settings' && <SettingsView />}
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
