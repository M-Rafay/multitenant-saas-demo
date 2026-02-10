"""
Tenant Middleware: Automatic tenant identification and context management
Supports multiple identification methods: subdomain, header, domain
"""

from django.http import JsonResponse
from django.core.cache import cache
from django.conf import settings
import logging
import threading

logger = logging.getLogger('tenants')

# Thread-local storage for current tenant context
_thread_locals = threading.local()


def get_current_tenant():
    """Get current tenant from thread-local storage"""
    return getattr(_thread_locals, 'tenant', None)


def set_current_tenant(tenant):
    """Set current tenant in thread-local storage"""
    _thread_locals.tenant = tenant


def clear_current_tenant():
    """Clear current tenant from thread-local storage"""
    if hasattr(_thread_locals, 'tenant'):
        delattr(_thread_locals, 'tenant')


class TenantMiddleware:
    """
    Middleware to identify and set tenant context for each request
    
    Tenant Identification Methods (in order of priority):
    1. X-Tenant-ID header (API requests)
    2. X-Tenant-Schema header (explicit schema name)
    3. Subdomain extraction (tenant.example.com)
    4. Full domain lookup (custom domains)
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        self.isolation_strategy = getattr(settings, 'TENANT_ISOLATION_STRATEGY', 'SHARED_SCHEMA')
    
    def __call__(self, request):
        tenant = None
        identification_method = None
        
        try:
            # Method 1: Check for X-Tenant-ID header (UUID)
            tenant_id = request.headers.get('X-Tenant-ID')
            if tenant_id:
                tenant = self._get_tenant_by_id(tenant_id)
                identification_method = 'header_id'
            
            # Method 2: Check for X-Tenant-Schema header
            if not tenant:
                schema_name = request.headers.get('X-Tenant-Schema')
                if schema_name:
                    tenant = self._get_tenant_by_schema(schema_name)
                    identification_method = 'header_schema'
            
            # Method 3: Extract from subdomain
            if not tenant:
                host = request.get_host().split(':')[0]  # Remove port
                tenant = self._get_tenant_from_host(host)
                if tenant:
                    identification_method = 'subdomain' if '.' in host else 'domain'
            
            # Validate tenant
            if tenant and not tenant.is_active:
                logger.warning(f"Inactive tenant access attempt: {tenant.schema_name}")
                return JsonResponse({
                    'error': 'Tenant is not active',
                    'code': 'TENANT_INACTIVE'
                }, status=403)
            
            # Set tenant context
            if tenant:
                set_current_tenant(tenant)
                request.tenant = tenant
                
                # Log tenant access
                logger.info(
                    f"Tenant identified: {tenant.schema_name} "
                    f"(method: {identification_method}, "
                    f"strategy: {tenant.isolation_strategy})"
                )
                
                # Apply schema routing for SEPARATE_SCHEMAS strategy
                if self.isolation_strategy == 'SEPARATE_SCHEMAS':
                    self._set_schema(tenant.schema_name)
                
                # Apply database routing for SEPARATE_DATABASES strategy
                elif self.isolation_strategy == 'SEPARATE_DATABASES':
                    request.tenant_db = tenant.database_name
            
            else:
                # No tenant identified - public routes only
                request.tenant = None
                logger.debug(f"No tenant identified for request to {request.path}")
            
            # Process request
            response = self.get_response(request)
            
            # Add tenant info to response headers (debugging)
            if tenant and settings.DEBUG:
                response['X-Tenant-Schema'] = tenant.schema_name
                response['X-Tenant-Strategy'] = tenant.isolation_strategy
            
            return response
        
        finally:
            # Always clear tenant context after request
            clear_current_tenant()
    
    def _get_tenant_by_id(self, tenant_id):
        """Get tenant by UUID with caching"""
        cache_key = f'tenant:id:{tenant_id}'
        tenant = cache.get(cache_key)
        
        if not tenant:
            from tenants.models import Tenant
            try:
                tenant = Tenant.objects.get(id=tenant_id)
                cache.set(cache_key, tenant, timeout=300)  # Cache for 5 minutes
            except Tenant.DoesNotExist:
                logger.warning(f"Tenant not found by ID: {tenant_id}")
                return None
        
        return tenant
    
    def _get_tenant_by_schema(self, schema_name):
        """Get tenant by schema name with caching"""
        cache_key = f'tenant:schema:{schema_name}'
        tenant = cache.get(cache_key)
        
        if not tenant:
            from tenants.models import Tenant
            try:
                tenant = Tenant.objects.get(schema_name=schema_name)
                cache.set(cache_key, tenant, timeout=300)
            except Tenant.DoesNotExist:
                logger.warning(f"Tenant not found by schema: {schema_name}")
                return None
        
        return tenant
    
    def _get_tenant_from_host(self, host):
        """
        Extract tenant from host using multiple strategies:
        1. Subdomain: tenant.example.com -> tenant
        2. Full domain: customdomain.com -> lookup in Domain model
        """
        cache_key = f'tenant:host:{host}'
        tenant = cache.get(cache_key)
        
        if tenant:
            return tenant
        
        from tenants.models import Tenant
        
        # Strategy 1: Subdomain extraction
        parts = host.split('.')
        if len(parts) >= 2:
            subdomain = parts[0]
            
            # Check if subdomain matches a tenant slug or schema_name
            try:
                tenant = Tenant.objects.get(slug=subdomain, is_active=True)
                cache.set(cache_key, tenant, timeout=300)
                return tenant
            except Tenant.DoesNotExist:
                pass
            
            try:
                tenant = Tenant.objects.get(schema_name=subdomain, is_active=True)
                cache.set(cache_key, tenant, timeout=300)
                return tenant
            except Tenant.DoesNotExist:
                pass
        
        # Strategy 2: Full domain lookup
        tenant = Tenant.objects.active_tenants().get_by_domain(host)
        if tenant:
            cache.set(cache_key, tenant, timeout=300)
        
        return tenant
    
    def _set_schema(self, schema_name):
        """
        Set PostgreSQL schema for SEPARATE_SCHEMAS strategy
        Uses PostgreSQL search_path
        """
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute(f"SET search_path TO {schema_name}, public")
            logger.debug(f"Schema set to: {schema_name}")


class TenantAccessControlMiddleware:
    """
    Additional middleware for enforcing tenant-level access control
    Should be placed after TenantMiddleware in settings
    """
    
    def __init__(self, get_response):
        self.get_response = get_response
        self.public_paths = ['/health/', '/api/public/', '/admin/']
    
    def __call__(self, request):
        # Allow public paths without tenant
        if any(request.path.startswith(path) for path in self.public_paths):
            return self.get_response(request)
        
        # Require tenant for all other paths
        if not hasattr(request, 'tenant') or not request.tenant:
            return JsonResponse({
                'error': 'Tenant identification required',
                'code': 'TENANT_REQUIRED',
                'hint': 'Provide X-Tenant-ID header or use tenant subdomain'
            }, status=400)
        
        return self.get_response(request)
