# Deployment Guide: Multi-Tenant SaaS Architecture

## Table of Contents
1. [Local Development Setup](#local-development-setup)
2. [Production Deployment](#production-deployment)
3. [Performance Optimization](#performance-optimization)
4. [Security Hardening](#security-hardening)
5. [Monitoring & Observability](#monitoring--observability)
6. [Troubleshooting](#troubleshooting)

---

## Local Development Setup

### Prerequisites
- Python 3.11+
- PostgreSQL 14+
- Redis 7+
- Docker & Docker Compose (optional)

### Option 1: Docker Compose (Recommended)

```bash
# Clone repository
git clone https://github.com/yourusername/multitenant-saas-demo.git
cd multitenant-saas-demo

# Start all services
docker-compose up -d

# Run migrations
docker-compose exec web python manage.py migrate

# Create sample tenants
docker-compose exec web python manage.py create_sample_tenants

# Access application
open http://localhost:8000
```

### Option 2: Manual Setup

```bash
# Create virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Setup environment
cp .env.example .env
# Edit .env with your database credentials

# Create database
createdb multitenant_saas

# Run migrations
python manage.py migrate

# Create sample tenants
python manage.py create_sample_tenants

# Start development server
python manage.py runserver
```

### Testing the Setup

```bash
# Run tests
pytest tenants/tests.py -v

# Test tenant access via header
curl -H "X-Tenant-Schema: acme" http://localhost:8000/api/products/

# Test via subdomain (requires hosts file modification)
# Add to /etc/hosts: 127.0.0.1 acme.localhost
curl http://acme.localhost:8000/api/products/
```

---

## Production Deployment

### AWS Deployment (RDS + ECS)

#### 1. Database Setup

```bash
# Create RDS PostgreSQL instance
aws rds create-db-instance \
  --db-instance-identifier multitenant-db \
  --db-instance-class db.t3.medium \
  --engine postgres \
  --engine-version 14.7 \
  --master-username postgres \
  --master-user-password <PASSWORD> \
  --allocated-storage 100 \
  --storage-type gp3 \
  --backup-retention-period 7 \
  --multi-az

# Create ElastiCache Redis cluster
aws elasticache create-cache-cluster \
  --cache-cluster-id multitenant-cache \
  --engine redis \
  --cache-node-type cache.t3.medium \
  --num-cache-nodes 1
```

#### 2. Container Registry

```bash
# Build and push Docker image
aws ecr get-login-password --region us-east-1 | \
  docker login --username AWS --password-stdin <ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com

docker build -t multitenant-saas .
docker tag multitenant-saas:latest <ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com/multitenant-saas:latest
docker push <ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com/multitenant-saas:latest
```

#### 3. ECS Task Definition

```json
{
  "family": "multitenant-saas",
  "networkMode": "awsvpc",
  "containerDefinitions": [
    {
      "name": "django",
      "image": "<ACCOUNT_ID>.dkr.ecr.us-east-1.amazonaws.com/multitenant-saas:latest",
      "cpu": 512,
      "memory": 1024,
      "portMappings": [
        {
          "containerPort": 8000,
          "protocol": "tcp"
        }
      ],
      "environment": [
        {"name": "DB_HOST", "value": "<RDS_ENDPOINT>"},
        {"name": "REDIS_URL", "value": "redis://<ELASTICACHE_ENDPOINT>:6379/1"},
        {"name": "TENANT_ISOLATION_STRATEGY", "value": "SHARED_SCHEMA"}
      ],
      "secrets": [
        {"name": "SECRET_KEY", "valueFrom": "arn:aws:secretsmanager:..."},
        {"name": "DB_PASSWORD", "valueFrom": "arn:aws:secretsmanager:..."}
      ]
    }
  ]
}
```

#### 4. Application Load Balancer

```bash
# Create ALB with tenant routing
# Path-based routing: /tenant/{tenant_id}/*
# Host-based routing: *.yourdomain.com

# Target group health check
# Path: /health/
# Interval: 30s
# Timeout: 5s
# Healthy threshold: 2
```

### Azure Deployment (PostgreSQL + AKS)

#### 1. Create Azure Resources

```bash
# Create resource group
az group create --name multitenant-rg --location eastus

# Create PostgreSQL Flexible Server
az postgres flexible-server create \
  --resource-group multitenant-rg \
  --name multitenant-db \
  --location eastus \
  --admin-user postgres \
  --admin-password <PASSWORD> \
  --sku-name Standard_D2s_v3 \
  --version 14

# Create Azure Cache for Redis
az redis create \
  --resource-group multitenant-rg \
  --name multitenant-cache \
  --location eastus \
  --sku Standard \
  --vm-size c1
```

#### 2. Kubernetes Deployment

```yaml
# kubernetes/deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: multitenant-saas
spec:
  replicas: 3
  selector:
    matchLabels:
      app: multitenant-saas
  template:
    metadata:
      labels:
        app: multitenant-saas
    spec:
      containers:
      - name: django
        image: youracr.azurecr.io/multitenant-saas:latest
        ports:
        - containerPort: 8000
        env:
        - name: DB_HOST
          valueFrom:
            secretKeyRef:
              name: db-credentials
              key: host
        - name: REDIS_URL
          valueFrom:
            secretKeyRef:
              name: cache-credentials
              key: url
        resources:
          requests:
            memory: "512Mi"
            cpu: "500m"
          limits:
            memory: "1Gi"
            cpu: "1000m"
```

---

## Performance Optimization

### 1. Database Indexing Strategy

```sql
-- Composite indexes for tenant-scoped queries
CREATE INDEX idx_products_tenant_active 
ON products(tenant_id, is_active, created_at DESC);

CREATE INDEX idx_orders_tenant_status_date 
ON orders(tenant_id, status, created_at DESC);

CREATE INDEX idx_order_items_tenant_order 
ON order_items(tenant_id, order_id);

-- Partial indexes for common filters
CREATE INDEX idx_products_tenant_active_partial 
ON products(tenant_id, created_at DESC) 
WHERE is_active = true;

-- Consider pg_trgm for text search
CREATE EXTENSION pg_trgm;
CREATE INDEX idx_products_name_trgm 
ON products USING gin (name gin_trgm_ops);
```

### 2. Query Optimization

```python
# Bad: N+1 queries
orders = Order.objects.current_tenant()
for order in orders:
    print(order.customer.name)  # Additional query each time
    for item in order.items.all():  # Additional queries
        print(item.product.name)

# Good: Optimized prefetching
orders = Order.objects.current_tenant()\
    .select_related('customer')\
    .prefetch_related('items__product')
```

### 3. Redis Caching Strategy

```python
from django.core.cache import cache
from django.conf import settings

def get_tenant_by_id(tenant_id):
    """Cached tenant lookup"""
    cache_key = f'tenant:id:{tenant_id}'
    tenant = cache.get(cache_key)
    
    if not tenant:
        tenant = Tenant.objects.get(id=tenant_id)
        cache.set(cache_key, tenant, timeout=300)
    
    return tenant

# Cache invalidation on tenant update
def update_tenant(tenant):
    tenant.save()
    cache.delete(f'tenant:id:{tenant.id}')
    cache.delete(f'tenant:schema:{tenant.schema_name}')
```

### 4. Connection Pooling

```python
# settings.py
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'CONN_MAX_AGE': 600,  # Connection persistence
        'OPTIONS': {
            'connect_timeout': 10,
            'options': '-c statement_timeout=30000',  # 30s timeout
        }
    }
}

# Use pgBouncer for connection pooling
# pgbouncer.ini
[databases]
multitenant_saas = host=localhost port=5432 dbname=multitenant_saas

[pgbouncer]
pool_mode = transaction
max_client_conn = 1000
default_pool_size = 25
```

---

## Security Hardening

### 1. Environment Variables (Production)

```bash
# Use AWS Secrets Manager or Azure Key Vault
# Never commit secrets to repository

# Example: Retrieve from AWS Secrets Manager
aws secretsmanager get-secret-value \
  --secret-id multitenant/production/django \
  --query SecretString --output text
```

### 2. Database Security

```python
# settings.py - Production
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'OPTIONS': {
            'sslmode': 'require',  # Enforce SSL
            'connect_timeout': 10,
        }
    }
}

# Database user permissions (minimal privilege)
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_user;
REVOKE ALL ON SCHEMA public FROM public;
```

### 3. HTTPS & Security Headers

```python
# settings.py - Production
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_BROWSER_XSS_FILTER = True
X_FRAME_OPTIONS = 'DENY'
```

### 4. Rate Limiting

```python
from django.core.cache import cache
from django.http import HttpResponse

class RateLimitMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
    
    def __call__(self, request):
        # Rate limit per tenant
        if request.tenant:
            key = f'ratelimit:{request.tenant.id}:{request.META.get("REMOTE_ADDR")}'
            count = cache.get(key, 0)
            
            if count > 1000:  # 1000 requests per hour
                return HttpResponse('Rate limit exceeded', status=429)
            
            cache.set(key, count + 1, timeout=3600)
        
        return self.get_response(request)
```

---

## Monitoring & Observability

### 1. Application Metrics

```python
# Install prometheus_client
from prometheus_client import Counter, Histogram

tenant_requests = Counter(
    'tenant_requests_total',
    'Total requests per tenant',
    ['tenant_schema', 'method', 'endpoint']
)

query_duration = Histogram(
    'database_query_duration_seconds',
    'Database query duration',
    ['tenant_schema', 'model']
)

# In middleware
tenant_requests.labels(
    tenant_schema=request.tenant.schema_name,
    method=request.method,
    endpoint=request.path
).inc()
```

### 2. CloudWatch / Azure Monitor

```python
import logging
import boto3

cloudwatch = boto3.client('cloudwatch')

def log_tenant_metric(tenant, metric_name, value):
    cloudwatch.put_metric_data(
        Namespace='MultiTenantSaaS',
        MetricData=[
            {
                'MetricName': metric_name,
                'Value': value,
                'Unit': 'Count',
                'Dimensions': [
                    {'Name': 'TenantSchema', 'Value': tenant.schema_name},
                    {'Name': 'Environment', 'Value': 'production'},
                ]
            }
        ]
    )
```

### 3. Health Checks

```python
# views.py
from django.http import JsonResponse
from django.db import connection

def health_check(request):
    try:
        # Check database
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
        
        # Check Redis
        from django.core.cache import cache
        cache.set('health', 'ok', 10)
        
        return JsonResponse({'status': 'healthy'})
    
    except Exception as e:
        return JsonResponse({
            'status': 'unhealthy',
            'error': str(e)
        }, status=503)
```

---

## Troubleshooting

### Common Issues

#### 1. Tenant Not Found
```
Error: No tenant identified for request
Solution: Verify X-Tenant-ID header or subdomain configuration
```

#### 2. Cross-Tenant Data Leak
```
Error: Attempted cross-tenant access
Solution: Ensure all queries use .current_tenant() or proper filtering
```

#### 3. Schema Migration Failures
```
Error: Migration failed in schema X
Solution: Run migrations per schema: SET search_path TO schema_name
```

### Performance Debugging

```python
# Enable query logging
LOGGING = {
    'version': 1,
    'handlers': {
        'console': {'class': 'logging.StreamHandler'},
    },
    'loggers': {
        'django.db.backends': {
            'handlers': ['console'],
            'level': 'DEBUG',
        },
    },
}

# Use Django Debug Toolbar
INSTALLED_APPS += ['debug_toolbar']
MIDDLEWARE = ['debug_toolbar.middleware.DebugToolbarMiddleware'] + MIDDLEWARE
```

---

## Scaling Considerations

### When to Scale Horizontally

- **Shared Schema**: 10,000+ tenants → Add read replicas
- **Separate Schemas**: 1,000+ tenants → Consider sharding
- **Separate Databases**: 100+ tenants → Automated database provisioning

### Database Sharding Strategy

```python
class TenantShardRouter:
    """Route tenants to different database shards"""
    
    def db_for_read(self, model, **hints):
        tenant = get_current_tenant()
        if tenant:
            # Simple hash-based sharding
            shard_id = hash(tenant.id) % 3  # 3 shards
            return f'tenant_shard_{shard_id}'
        return 'default'
```

---

## Support & Resources

- **Documentation**: [Full API Docs](https://docs.yourapp.com)
- **Issues**: [GitHub Issues](https://github.com/yourusername/multitenant-saas-demo/issues)
- **Discussions**: [GitHub Discussions](https://github.com/yourusername/multitenant-saas-demo/discussions)

## License

MIT License - See LICENSE file for details
