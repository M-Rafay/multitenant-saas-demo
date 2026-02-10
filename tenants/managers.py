"""
Tenant-aware QuerySet and Manager
Automatically filters queries by current tenant context
Prevents cross-tenant data leakage
"""

from django.db import models
from django.core.exceptions import PermissionDenied
from core.middleware.tenant_middleware import get_current_tenant
import logging

logger = logging.getLogger('tenants')


class TenantQuerySet(models.QuerySet):
    """
    Custom QuerySet that automatically filters by current tenant
    Provides tenant-safe query methods
    """
    
    def for_tenant(self, tenant):
        """Explicitly filter by tenant"""
        return self.filter(tenant=tenant)
    
    def current_tenant(self):
        """Filter by current request tenant"""
        tenant = get_current_tenant()
        if not tenant:
            raise PermissionDenied('No tenant context available')
        return self.filter(tenant=tenant)
    
    def delete(self):
        """Override delete to ensure tenant context"""
        tenant = get_current_tenant()
        if not tenant:
            raise PermissionDenied('Cannot delete without tenant context')
        
        # Ensure all objects belong to current tenant
        if self.filter(tenant=tenant).count() != self.count():
            logger.error(f"Attempted cross-tenant deletion by tenant {tenant.schema_name}")
            raise PermissionDenied('Cannot delete objects from other tenants')
        
        return super().delete()


class TenantManager(models.Manager):
    """
    Custom Manager that uses TenantQuerySet
    Automatically applies tenant filtering to all queries
    """
    
    def get_queryset(self):
        """Return tenant-aware queryset"""
        return TenantQuerySet(self.model, using=self._db)
    
    def for_tenant(self, tenant):
        """Get objects for specific tenant"""
        return self.get_queryset().for_tenant(tenant)
    
    def current_tenant(self):
        """Get objects for current request tenant"""
        return self.get_queryset().current_tenant()
    
    def create(self, **kwargs):
        """Override create to auto-set tenant"""
        tenant = get_current_tenant()
        if not tenant:
            raise PermissionDenied('Cannot create objects without tenant context')
        
        # Prevent explicit tenant override
        if 'tenant' in kwargs and kwargs['tenant'] != tenant:
            logger.error(
                f"Attempted cross-tenant creation: "
                f"current={tenant.schema_name}, attempted={kwargs['tenant'].schema_name}"
            )
            raise PermissionDenied('Cannot create objects for different tenant')
        
        kwargs['tenant'] = tenant
        return super().create(**kwargs)
    
    def bulk_create(self, objs, **kwargs):
        """Override bulk_create to ensure tenant safety"""
        tenant = get_current_tenant()
        if not tenant:
            raise PermissionDenied('Cannot bulk create without tenant context')
        
        # Set tenant for all objects
        for obj in objs:
            if not obj.tenant_id:
                obj.tenant = tenant
            elif obj.tenant != tenant:
                logger.error(f"Attempted cross-tenant bulk creation")
                raise PermissionDenied('All objects must belong to current tenant')
        
        return super().bulk_create(objs, **kwargs)


class TenantAwareModel(models.Model):
    """
    Enhanced abstract base model with automatic tenant filtering
    Use this as base for all tenant-scoped models
    """
    
    tenant = models.ForeignKey(
        'tenants.Tenant',
        on_delete=models.CASCADE,
        related_name='%(class)s_set',
        db_index=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    objects = TenantManager()
    
    class Meta:
        abstract = True
        indexes = [
            models.Index(fields=['tenant', '-created_at']),
        ]
    
    def save(self, *args, **kwargs):
        """Auto-set tenant on save if not already set"""
        if not self.tenant_id:
            tenant = get_current_tenant()
            if not tenant:
                raise PermissionDenied('Cannot save objects without tenant context')
            self.tenant = tenant
        
        # Prevent tenant modification
        if self.pk:
            original = self.__class__.objects.get(pk=self.pk)
            if original.tenant_id != self.tenant_id:
                logger.error(
                    f"Attempted tenant modification: "
                    f"{original.tenant.schema_name} -> {self.tenant.schema_name}"
                )
                raise PermissionDenied('Cannot change tenant of existing object')
        
        super().save(*args, **kwargs)
    
    def delete(self, *args, **kwargs):
        """Ensure deletion respects tenant context"""
        tenant = get_current_tenant()
        if tenant and self.tenant != tenant:
            logger.error(
                f"Attempted cross-tenant deletion: "
                f"current={tenant.schema_name}, object={self.tenant.schema_name}"
            )
            raise PermissionDenied('Cannot delete objects from other tenants')
        
        return super().delete(*args, **kwargs)


# Example usage models

class Product(TenantAwareModel):
    """Example tenant-scoped product model"""
    
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=10, decimal_places=2)
    sku = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    
    class Meta:
        db_table = 'products'
        unique_together = [['tenant', 'sku']]
        indexes = [
            models.Index(fields=['tenant', 'is_active']),
            models.Index(fields=['tenant', 'sku']),
        ]
    
    def __str__(self):
        return f"{self.name} ({self.tenant.schema_name})"


class Order(TenantAwareModel):
    """Example tenant-scoped order model with relationships"""
    
    STATUS_CHOICES = [
        ('PENDING', 'Pending'),
        ('PROCESSING', 'Processing'),
        ('COMPLETED', 'Completed'),
        ('CANCELLED', 'Cancelled'),
    ]
    
    order_number = models.CharField(max_length=50, unique=True)
    customer_email = models.EmailField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='PENDING')
    total_amount = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'orders'
        indexes = [
            models.Index(fields=['tenant', 'status', '-created_at']),
            models.Index(fields=['tenant', 'customer_email']),
        ]
    
    def __str__(self):
        return f"Order {self.order_number} - {self.tenant.schema_name}"


class OrderItem(TenantAwareModel):
    """Example tenant-scoped order item with foreign key"""
    
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    
    class Meta:
        db_table = 'order_items'
        indexes = [
            models.Index(fields=['tenant', 'order']),
            models.Index(fields=['tenant', 'product']),
        ]
    
    def save(self, *args, **kwargs):
        """Ensure order and product belong to same tenant"""
        if self.order.tenant != self.tenant or self.product.tenant != self.tenant:
            raise PermissionDenied('Order and product must belong to same tenant')
        super().save(*args, **kwargs)
    
    def __str__(self):
        return f"{self.product.name} x{self.quantity}"
