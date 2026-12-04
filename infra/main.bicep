@description('Azure region for all resources.')
param location string = resourceGroup().location

@description('Base application and environment name.')
@minLength(3)
@maxLength(24)
param appName string = 'chattamai'

@description('Environment stage (prod, staging, dev).')
param environment string = 'prod'

@description('Container image tag to deploy (e.g. myacr.azurecr.io/chattamai:v1.0.0).')
param containerImage string = 'mcr.microsoft.com/azuredocs/aci-helloworld:latest'

@description('CPU cores allocated to the container instance.')
param cpu string = '1.0'

@description('Memory allocated to the container instance.')
param memory string = '2.0Gi'

@description('Minimum container replicas (0 for scale-to-zero, 1+ for high availability).')
param minReplicas int = 1

@description('Maximum container replicas. Keep at 1 unless the SQLite database, FAISS index and in-memory rate limiter are moved to shared services: each replica holds its own copy of that state.')
param maxReplicas int = 1

@description('Enable persistent Azure File share for FAISS and SQLite (/app/data). Disable for Express/Student serverless environments.')
param enablePersistentStorage bool = false

// --- Secrets and API Keys ---
@secure()
@description('Secret key used for JWT signing and session validation.')
param secretKey string

@secure()
@description('SQLAlchemy DATABASE_URL for the user/report store. Use a Postgres URL (e.g. the Supabase session pooler URI, port 5432) so accounts survive new revisions. When empty, falls back to SQLite on /app/data, which is lost unless enablePersistentStorage is true. Always pass it on re-deploys, or the app reverts to SQLite.')
param databaseUrl string = ''

@secure()
@description('OpenAI API Key for text-embedding-3-small embeddings.')
param openAiApiKey string = ''

@secure()
@description('Google Gemini API Key for Gemini 2.5 Flash LLM analysis.')
param geminiApiKey string = ''

@secure()
@description('NVIDIA NIM API Key for Nemotron-3.5-VL architectural blueprint vision.')
param nvidiaApiKey string = ''

@secure()
@description('Anthropic API Key for Claude LLM integration (optional).')
param anthropicApiKey string = ''

@secure()
@description('Admin Key for privileged registration and management endpoints.')
param adminKey string = ''

@description('Comma-separated emails of administrators: they may upload rule documents, re-index and decide on amendments. Everyone else can only read.')
param adminEmails string = ''

@secure()
@description('Google OAuth 2.0 Client ID.')
param googleClientId string = ''

@secure()
@description('Google OAuth 2.0 Client Secret.')
param googleClientSecret string = ''

@description('Redirect URI for Google OAuth callback.')
param googleRedirectUri string = ''

@description('LLM provider for analysis. Leave empty to pick from the supplied keys (Gemini, then Anthropic, then NVIDIA NIM). The matching API key must be supplied.')
@allowed([
  ''
  'gemini'
  'anthropic'
  'nim'
  'openai'
])
param llmProvider string = ''

@description('Embedding provider for the rule index. Leave empty to pick from the supplied keys (NVIDIA NIM if its key is set, otherwise OpenAI). Changing it rebuilds the index (embedding dimensions differ).')
@allowed([
  ''
  'nim'
  'openai'
])
param embeddingProvider string = ''

@description('Where rule vectors live: faiss (in the container, on the data volume) or pinecone (managed; needs pineconeApiKey). With pinecone, a fresh container restores the index from Pinecone instead of re-embedding the rulebook.')
@allowed([
  'faiss'
  'pinecone'
])
param vectorStoreProvider string = 'faiss'

@secure()
@description('Pinecone API key (only used when vectorStoreProvider is pinecone).')
param pineconeApiKey string = ''

@description('Pinecone index name. Created (serverless, cosine, embedding dimension) when it does not exist.')
param pineconeIndex string = 'chattamai-kbr'

@description('Cloud for a Pinecone index the app creates (aws, gcp or azure; the Starter plan allows aws only).')
param pineconeCloud string = 'aws'

@description('Region for a Pinecone index the app creates (the Starter plan allows us-east-1 only).')
param pineconeRegion string = 'us-east-1'

@description('Accept image / image-only PDF floor plans (POST /api/check/plan-ocr).')
param ocrEnabled bool = true

@description('OCR engine for floor plans. Leave empty to use PaddleOCR on NVIDIA NIM when the NVIDIA key is set, otherwise Tesseract (bundled in the image).')
@allowed([
  ''
  'nim'
  'tesseract'
])
param ocrProvider string = ''

@description('Number of reverse proxies in front of the app that append to X-Forwarded-For (Container Apps ingress = 1; add 1 if a Cloudflare Worker proxies to it).')
param trustedProxyCount int = 1

@description('Comma-delimited CORS allowed origins.')
param corsOrigins string = 'http://localhost:5173,http://localhost:8000'

@description('Enforce mandatory authentication on RAG endpoints.')
param authRequired bool = true

@description('Enforce mandatory TOTP 2FA step-up authentication.')
param totpRequired bool = false

@description('Let anyone create an account from the sign-up form. Off by default: registration then needs the admin key. Turn on only if you accept public sign-ups (each account can run LLM-backed checks).')
param allowSelfRegistration bool = false

// --- Providers: always passed to the app explicitly, never auto-detected there ---
var resolvedLlmProvider = !empty(llmProvider) ? llmProvider : (!empty(geminiApiKey) ? 'gemini' : (!empty(anthropicApiKey) ? 'anthropic' : (!empty(nvidiaApiKey) ? 'nim' : 'gemini')))
var resolvedEmbeddingProvider = !empty(embeddingProvider) ? embeddingProvider : (!empty(nvidiaApiKey) ? 'nim' : 'openai')
var resolvedOcrProvider = !empty(ocrProvider) ? ocrProvider : (!empty(nvidiaApiKey) ? 'nim' : 'tesseract')

// --- Resource Unique Names ---
var uniqueSuffix = uniqueString(resourceGroup().id)
var logAnalyticsName = '${appName}-logs-${uniqueSuffix}'
var acrName = '${replace(appName, '-', '')}acr${uniqueSuffix}'
var storageAccountName = 'st${replace(appName, '-', '')}${take(uniqueSuffix, 8)}'
var fileShareName = 'chattam-data'
var appEnvName = '${appName}-env-${uniqueSuffix}'
var containerAppName = '${appName}-${environment}'

// 1. Log Analytics Workspace for Container Monitoring & Logs
resource logAnalytics 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: logAnalyticsName
  location: location
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
  }
}

// 2. Azure Container Registry (ACR)
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: acrName
  location: location
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: true
  }
}

// 3. Azure Storage Account & File Share for Persistent FAISS & SQLite Storage
resource storageAccount 'Microsoft.Storage/storageAccounts@2023-01-01' = if (enablePersistentStorage) {
  name: storageAccountName
  location: location
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    accessTier: 'Hot'
    supportsHttpsTrafficOnly: true
    minimumTlsVersion: 'TLS1_2'
  }
}

resource fileService 'Microsoft.Storage/storageAccounts/fileServices@2023-01-01' = if (enablePersistentStorage) {
  parent: storageAccount
  name: 'default'
}

resource fileShare 'Microsoft.Storage/storageAccounts/fileServices/shares@2023-01-01' = if (enablePersistentStorage) {
  parent: fileService
  name: fileShareName
  properties: {
    shareQuota: 50
  }
}

// 4. Azure Container Apps Managed Environment
resource containerAppEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: appEnvName
  location: location
  properties: {
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logAnalytics.properties.customerId
        sharedKey: logAnalytics.listKeys().primarySharedKey
      }
    }
  }
}

// 5. Mount Azure File Share into ACA Managed Environment
resource envStorage 'Microsoft.App/managedEnvironments/storages@2024-03-01' = if (enablePersistentStorage) {
  parent: containerAppEnv
  name: 'chattam-storage-mount'
  properties: {
    azureFile: {
      accountName: storageAccount.name
      accountKey: storageAccount.listKeys().keys[0].value
      shareName: fileShare.name
      accessMode: 'ReadWrite'
    }
  }
}

// 6. Azure Container App (FastAPI Backend + React Frontend Bundle)
resource containerApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: containerAppName
  location: location
  dependsOn: [
    envStorage
  ]
  properties: {
    managedEnvironmentId: containerAppEnv.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8000
        transport: 'auto'
        allowInsecure: false
      }
      registries: [
        {
          server: acr.properties.loginServer
          username: acr.listCredentials().username
          passwordSecretRef: 'acr-password'
        }
      ]
      secrets: [
        {
          name: 'acr-password'
          value: acr.listCredentials().passwords[0].value
        }
        {
          name: 'secret-key'
          value: secretKey
        }
        {
          name: 'database-url'
          value: empty(databaseUrl) ? 'sqlite:////app/data/chattamai.db' : databaseUrl
        }
        {
          name: 'openai-api-key'
          value: empty(openAiApiKey) ? 'none' : openAiApiKey
        }
        {
          name: 'gemini-api-key'
          value: empty(geminiApiKey) ? 'none' : geminiApiKey
        }
        {
          name: 'nvidia-api-key'
          value: empty(nvidiaApiKey) ? 'none' : nvidiaApiKey
        }
        {
          name: 'anthropic-api-key'
          value: empty(anthropicApiKey) ? 'none' : anthropicApiKey
        }
        {
          name: 'pinecone-api-key'
          value: empty(pineconeApiKey) ? 'none' : pineconeApiKey
        }
        {
          name: 'admin-key'
          value: empty(adminKey) ? uniqueString(resourceGroup().id, secretKey, 'admin') : adminKey
        }
        {
          name: 'google-client-id'
          value: empty(googleClientId) ? 'none' : googleClientId
        }
        {
          name: 'google-client-secret'
          value: empty(googleClientSecret) ? 'none' : googleClientSecret
        }
      ]
    }
    template: {
      volumes: enablePersistentStorage ? [
        {
          name: 'data-volume'
          storageType: 'AzureFile'
          storageName: 'chattam-storage-mount'
        }
      ] : [
        {
          name: 'data-volume'
          storageType: 'EmptyDir'
        }
      ]
      containers: [
        {
          name: 'chattamai-service'
          image: containerImage
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          volumeMounts: [
            {
              volumeName: 'data-volume'
              mountPath: '/app/data'
            }
          ]
          env: [
            {
              name: 'PORT'
              value: '8000'
            }
            {
              name: 'LLM_PROVIDER'
              value: resolvedLlmProvider
            }
            {
              name: 'EMBEDDING_PROVIDER'
              value: resolvedEmbeddingProvider
            }
            {
              name: 'TRUSTED_PROXY_COUNT'
              value: string(trustedProxyCount)
            }
            {
              name: 'DATABASE_URL'
              secretRef: 'database-url'
            }
            {
              name: 'KBR_DATA_DIR'
              value: '/app/data/kbr'
            }
            {
              name: 'INDEX_DIR'
              value: '/app/data/index'
            }
            {
              name: 'VECTOR_STORE_PROVIDER'
              value: vectorStoreProvider
            }
            {
              name: 'PINECONE_API_KEY'
              secretRef: 'pinecone-api-key'
            }
            {
              name: 'PINECONE_INDEX'
              value: pineconeIndex
            }
            {
              name: 'PINECONE_CLOUD'
              value: pineconeCloud
            }
            {
              name: 'PINECONE_REGION'
              value: pineconeRegion
            }
            {
              name: 'SECRET_KEY'
              secretRef: 'secret-key'
            }
            {
              name: 'OPENAI_API_KEY'
              secretRef: 'openai-api-key'
            }
            {
              name: 'GEMINI_API_KEY'
              secretRef: 'gemini-api-key'
            }
            {
              name: 'NVIDIA_API_KEY'
              secretRef: 'nvidia-api-key'
            }
            {
              name: 'ANTHROPIC_API_KEY'
              secretRef: 'anthropic-api-key'
            }
            {
              name: 'ADMIN_KEY'
              secretRef: 'admin-key'
            }
            {
              name: 'ADMIN_EMAILS'
              value: adminEmails
            }
            {
              name: 'GOOGLE_CLIENT_ID'
              secretRef: 'google-client-id'
            }
            {
              name: 'GOOGLE_CLIENT_SECRET'
              secretRef: 'google-client-secret'
            }
            {
              name: 'GOOGLE_REDIRECT_URI'
              value: empty(googleRedirectUri) ? 'https://${containerAppName}.${containerAppEnv.properties.defaultDomain}/login' : googleRedirectUri
            }
            {
              name: 'CORS_ORIGINS'
              value: corsOrigins
            }
            {
              name: 'AUTH_REQUIRED'
              value: authRequired ? 'true' : 'false'
            }
            {
              name: 'TOTP_REQUIRED'
              value: totpRequired ? 'true' : 'false'
            }
            {
              name: 'ALLOW_SELF_REGISTRATION'
              value: allowSelfRegistration ? 'true' : 'false'
            }
            {
              name: 'OCR_ENABLED'
              value: ocrEnabled ? 'true' : 'false'
            }
            {
              name: 'OCR_PROVIDER'
              value: resolvedOcrProvider
            }
          ]
          probes: [
            {
              // Process is up. Never depends on providers or the index, so a
              // missing API key cannot make Container Apps restart-loop the app.
              type: 'Liveness'
              httpGet: {
                path: '/api/health/live'
                port: 8000
              }
              initialDelaySeconds: 20
              periodSeconds: 30
              failureThreshold: 3
            }
            {
              // 503 until LLM, embeddings, a non-empty index and the DB are
              // ready (the index is built in the background on first boot).
              type: 'Readiness'
              httpGet: {
                path: '/api/health/ready'
                port: 8000
              }
              initialDelaySeconds: 10
              periodSeconds: 15
              failureThreshold: 3
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: maxReplicas
        rules: [
          {
            name: 'http-scaling-rule'
            http: {
              metadata: {
                concurrentRequests: '50'
              }
            }
          }
        ]
      }
    }
  }
}

// --- Outputs ---
output fqdn string = containerApp.properties.configuration.ingress.fqdn
output appUrl string = 'https://${containerApp.properties.configuration.ingress.fqdn}'
output acrLoginServer string = acr.properties.loginServer
output acrName string = acr.name
output storageAccountName string = enablePersistentStorage ? storageAccount.name : 'none'
