"""
Tenant models for multi-tenant SaaS architecture
Supports multiple isolation strategies: Shared Schema, Separate Schemas, Separate Databases
"""

from django.db import models
from django.contrib.postgres.fields import JSONField
from django.core.validators import RegexValidator
from django.utils import timezone
import uuid


class TenantManager(models.Manager):
    """Custom manager for tenant-specific operations"""
    
    def active_tenants(self):
        """Return only active tenants"""
        return self.filter(is_active=True)
    
    def get_by_domain(self, domain):
        """Get tenant by domain name"""
        try:
            domain_obj = Domain.objects.select_related('tenant').get(domain=domain)
            return domain_obj.tenant
        except Domain.DoesNotExist:
            return None


class Tenant(models.Model):
    """
    Core Tenant model representing individual customers/organizations
    Supports multiple isolation strategies through the isolation_strategy field
    """
    
    ISOLATION_STRATEGIES = [
        ('SHARED_SCHEMA', 'Shared Database, Shared Schema (Row-Level)'),
        ('SEPARATE_SCHEMAS', 'Shared Database, Separate Schemas'),
        ('SEPARATE_DATABASES', 'Separate Databases'),
    ]
    
    SUBSCRIPTION_PLANS = [
        ('FREE', 'Free Tier'),
        ('STARTER', 'Starter Plan'),
        ('PROFESSIONAL', 'Professional Plan'),
        ('ENTERPRISE', 'Enterprise Plan'),
    ]
    
    # Core Identity
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schema_name = models.CharField(
        max_length=63,
        unique=True,
        validators=[
            RegexValidator(
                regex='^[a-z][a-z0-9_]*$',
                message='Schema name must start with a letter and contain only lowercase letters, numbers, and underscores'
            )
        ],
        help_text='PostgreSQL schema name for this tenant'
    )
    name = models.CharField(max_length=255, help_text='Organization name')
    slug = models.SlugField(max_length=100, unique=True, help_text='URL-friendly identifier')
    
    # Isolation Strategy
    isolation_strategy = models.CharField(
        max_length=20,
        choices=ISOLATION_STRATEGIES,
        default='SHARED_SCHEMA',
        help_text='Data isolation approach for this tenant'
    )
    
    # Database Configuration (for SEPARATE_DATABASES strategy)
    database_name = models.CharField(
        max_length=63,
        blank=True,
        null=True,
        help_text='Dedicated database name (only for SEPARATE_DATABASES strategy)'
    )
    database_host = models.CharField(max_length=255, blank=True, null=True)
    database_port = models.IntegerField(default=5432, blank=True, null=True)
    
    # Subscription & Limits
    subscription_plan = models.CharField(
        max_length=20,
        choices=SUBSCRIPTION_PLANS,
        default='FREE'
    )
    max_users = models.IntegerField(default=5, help_text='Maximum users allowed')
    max_storage_gb = models.IntegerField(default=10, help_text='Storage limit in GB')
    
    # Metadata
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    # Settings (JSON field for flexible configuration)
    settings = models.JSONField(
        default=dict,
        blank=True,
        help_text='Tenant-specific configuration'
    )
    
    # Audit
    created_by = models.CharField(max_length=255, blank=True)
    
    objects = TenantManager()
    
    class Meta:
        db_table = 'tenants'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['schema_name']),
            models.Index(fields=['slug']),
            models.Index(fields=['is_active', 'created_at']),
        ]
    
    def __str__(self):
        return f"{self.name} ({self.schema_name})"
    
    def get_connection_params(self):
        """
        Get database connection parameters for this tenant
        Used in SEPARATE_DATABASES strategy
        """
        if self.isolation_strategy == 'SEPARATE_DATABASES':
            return {
                'NAME': self.database_name,
                'HOST': self.database_host,
                'PORT': self.database_port,
            }
        return None
    
    def is_within_limits(self, user_count=None, storage_used_gb=None):
        """Check if tenant is within subscription limits"""
        within_limits = True
        
        if user_count is not None and user_count > self.max_users:
            within_limits = False
        
        if storage_used_gb is not None and storage_used_gb > self.max_storage_gb:
            within_limits = False
        
        return within_limits
    
    def activate(self):
        """Activate tenant"""
        self.is_active = True
        self.save(update_fields=['is_active', 'updated_at'])
    
    def deactivate(self):
        """Deactivate tenant"""
        self.is_active = False
        self.save(update_fields=['is_active', 'updated_at'])


class Domain(models.Model):
    """
    Domain mapping for tenant identification
    Supports multiple domains per tenant (e.g., custom domains)
    """
    
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name='domains'
    )
    domain = models.CharField(max_length=255, unique=True, db_index=True)
    is_primary = models.BooleanField(default=False)
    is_verified = models.BooleanField(default=False)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'tenant_domains'
        ordering = ['-is_primary', 'domain']
        unique_together = [['tenant', 'is_primary']]
    
    def __str__(self):
        return f"{self.domain} -> {self.tenant.name}"
    
    def save(self, *args, **kwargs):
        """Ensure only one primary domain per tenant"""
        if self.is_primary:
            Domain.objects.filter(tenant=self.tenant, is_primary=True).update(is_primary=False)
        super().save(*args, **kwargs)


class TenantAwareModel(models.Model):
    """
    Abstract base model for all tenant-aware models
    Automatically handles tenant isolation in SHARED_SCHEMA strategy
    """
    
    tenant = models.ForeignKey(
        Tenant,
        on_delete=models.CASCADE,
        related_name='%(class)s_set'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        abstract = True
        indexes = [
            models.Index(fields=['tenant', 'created_at']),
        ]
    
    def save(self, *args, **kwargs):
        """Ensure tenant is set before saving"""
        if not self.tenant_id:
            raise ValueError('Tenant must be set before saving')
        super().save(*args, **kwargs)


class TenantUser(TenantAwareModel):
    """
    Example tenant-scoped user model
    Demonstrates row-level isolation pattern
    """
    
    ROLES = [
        ('OWNER', 'Owner'),
        ('ADMIN', 'Administrator'),
        ('MEMBER', 'Member'),
        ('VIEWER', 'Viewer'),
    ]
    
    user = models.ForeignKey('auth.User', on_delete=models.CASCADE)
    role = models.CharField(max_length=20, choices=ROLES, default='MEMBER')
    is_active = models.BooleanField(default=True)
    
    class Meta:
        db_table = 'tenant_users'
        unique_together = [['tenant', 'user']]
        indexes = [
            models.Index(fields=['tenant', 'user']),
            models.Index(fields=['tenant', 'is_active']),
        ]
    
    def __str__(self):
        return f"{self.user.username} @ {self.tenant.name} ({self.role})"


class TenantAuditLog(TenantAwareModel):
    """
    Audit logging for tenant actions
    Tracks all tenant-scoped operations for compliance
    """
    
    ACTION_TYPES = [
        ('CREATE', 'Create'),
        ('UPDATE', 'Update'),
        ('DELETE', 'Delete'),
        ('ACCESS', 'Access'),
    ]
    
    user = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True)
    action_type = models.CharField(max_length=20, choices=ACTION_TYPES)
    model_name = models.CharField(max_length=100)
    object_id = models.CharField(max_length=100)
    changes = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    
    class Meta:
        db_table = 'tenant_audit_logs'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['tenant', 'created_at']),
            models.Index(fields=['tenant', 'user', 'created_at']),
            models.Index(fields=['tenant', 'action_type', 'created_at']),
        ]
    
    def __str__(self):
        return f"{self.action_type} on {self.model_name}:{self.object_id} by {self.user}"
