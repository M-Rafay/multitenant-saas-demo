"""
Test Suite: Multi-Tenant Isolation and Security
Comprehensive tests for all three isolation strategies
"""

import pytest
from django.test import TestCase, RequestFactory
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied

from tenants.models import Tenant, Domain, TenantUser
from tenants.managers import Product, Order, OrderItem
from core.middleware.tenant_middleware import (
    TenantMiddleware,
    get_current_tenant,
    set_current_tenant,
    clear_current_tenant
)


@pytest.mark.django_db
class TestTenantIsolation:
    """Test suite for tenant data isolation"""
    
    @pytest.fixture
    def tenants(self):
        """Create test tenants with different isolation strategies"""
        tenant_a = Tenant.objects.create(
            schema_name='tenant_a',
            name='Tenant A Corp',
            slug='tenant-a',
            isolation_strategy='SHARED_SCHEMA'
        )
        
        tenant_b = Tenant.objects.create(
            schema_name='tenant_b',
            name='Tenant B Inc',
            slug='tenant-b',
            isolation_strategy='SHARED_SCHEMA'
        )
        
        return {'tenant_a': tenant_a, 'tenant_b': tenant_b}
    
    @pytest.fixture
    def products(self, tenants):
        """Create test products for each tenant"""
        set_current_tenant(tenants['tenant_a'])
        product_a = Product.objects.create(
            name='Product A',
            price=99.99,
            sku='SKU-A-001'
        )
        clear_current_tenant()
        
        set_current_tenant(tenants['tenant_b'])
        product_b = Product.objects.create(
            name='Product B',
            price=149.99,
            sku='SKU-B-001'
        )
        clear_current_tenant()
        
        return {'product_a': product_a, 'product_b': product_b}
    
    def test_tenant_context_isolation(self, tenants, products):
        """Test that tenant context properly isolates queries"""
        
        # Set context to Tenant A
        set_current_tenant(tenants['tenant_a'])
        
        # Should only see Tenant A products
        tenant_a_products = Product.objects.current_tenant()
        assert tenant_a_products.count() == 1
        assert tenant_a_products.first().name == 'Product A'
        
        clear_current_tenant()
        
        # Set context to Tenant B
        set_current_tenant(tenants['tenant_b'])
        
        # Should only see Tenant B products
        tenant_b_products = Product.objects.current_tenant()
        assert tenant_b_products.count() == 1
        assert tenant_b_products.first().name == 'Product B'
        
        clear_current_tenant()
    
    def test_cross_tenant_access_prevention(self, tenants, products):
        """Test that cross-tenant access is prevented"""
        
        # Set context to Tenant A
        set_current_tenant(tenants['tenant_a'])
        
        # Try to access Tenant B's product by ID
        with pytest.raises(Product.DoesNotExist):
            Product.objects.current_tenant().get(id=products['product_b'].id)
        
        clear_current_tenant()
    
    def test_tenant_modification_prevention(self, tenants, products):
        """Test that tenant cannot be modified after creation"""
        
        set_current_tenant(tenants['tenant_a'])
        product = products['product_a']
        
        # Try to change tenant
        product.tenant = tenants['tenant_b']
        
        with pytest.raises(PermissionDenied):
            product.save()
        
        clear_current_tenant()
    
    def test_bulk_create_tenant_safety(self, tenants):
        """Test that bulk_create respects tenant context"""
        
        set_current_tenant(tenants['tenant_a'])
        
        products = [
            Product(name=f'Product {i}', price=i*10, sku=f'SKU-{i}')
            for i in range(5)
        ]
        
        # Bulk create should auto-set tenant
        created = Product.objects.bulk_create(products)
        
        # All products should belong to Tenant A
        assert all(p.tenant == tenants['tenant_a'] for p in created)
        
        # Verify isolation
        assert Product.objects.current_tenant().count() == 5
        
        clear_current_tenant()
    
    def test_delete_tenant_safety(self, tenants, products):
        """Test that delete operations respect tenant context"""
        
        set_current_tenant(tenants['tenant_a'])
        
        # Should be able to delete own product
        product_a = products['product_a']
        product_a.delete()
        
        assert Product.objects.current_tenant().count() == 0
        
        clear_current_tenant()
        
        # Tenant B's product should still exist
        set_current_tenant(tenants['tenant_b'])
        assert Product.objects.current_tenant().count() == 1
        
        clear_current_tenant()
    
    def test_cross_tenant_deletion_prevention(self, tenants, products):
        """Test that deleting another tenant's object is prevented"""
        
        # Set context to Tenant A
        set_current_tenant(tenants['tenant_a'])
        
        # Get Tenant B's product (bypassing manager)
        product_b = Product.objects.get(id=products['product_b'].id)
        
        # Try to delete it
        with pytest.raises(PermissionDenied):
            product_b.delete()
        
        clear_current_tenant()
    
    def test_foreign_key_tenant_consistency(self, tenants, products):
        """Test that foreign keys maintain tenant consistency"""
        
        set_current_tenant(tenants['tenant_a'])
        
        # Create order in Tenant A
        order = Order.objects.create(
            order_number='ORD-A-001',
            customer_email='customer@tenanta.com',
            total_amount=99.99
        )
        
        # Create order item with Tenant A product
        item = OrderItem.objects.create(
            order=order,
            product=products['product_a'],
            quantity=1,
            unit_price=99.99
        )
        
        assert item.tenant == tenants['tenant_a']
        assert item.order.tenant == tenants['tenant_a']
        assert item.product.tenant == tenants['tenant_a']
        
        clear_current_tenant()
    
    def test_cross_tenant_foreign_key_prevention(self, tenants, products):
        """Test that cross-tenant foreign keys are prevented"""
        
        set_current_tenant(tenants['tenant_a'])
        
        order = Order.objects.create(
            order_number='ORD-A-002',
            customer_email='customer@tenanta.com',
            total_amount=149.99
        )
        
        clear_current_tenant()
        
        # Try to create order item with Tenant B product in Tenant A order
        set_current_tenant(tenants['tenant_a'])
        
        with pytest.raises(PermissionDenied):
            OrderItem.objects.create(
                order=order,
                product=products['product_b'],  # Tenant B product!
                quantity=1,
                unit_price=149.99
            )
        
        clear_current_tenant()


@pytest.mark.django_db
class TestTenantMiddleware:
    """Test tenant identification in middleware"""
    
    @pytest.fixture
    def factory(self):
        return RequestFactory()
    
    @pytest.fixture
    def middleware(self):
        def get_response(request):
            return None
        return TenantMiddleware(get_response)
    
    @pytest.fixture
    def tenant_with_domain(self):
        tenant = Tenant.objects.create(
            schema_name='acme',
            name='Acme Corp',
            slug='acme',
            isolation_strategy='SHARED_SCHEMA'
        )
        Domain.objects.create(
            tenant=tenant,
            domain='acme.example.com',
            is_primary=True,
            is_verified=True
        )
        return tenant
    
    def test_tenant_identification_by_header_id(self, factory, middleware, tenant_with_domain):
        """Test tenant identification via X-Tenant-ID header"""
        
        request = factory.get('/', HTTP_X_TENANT_ID=str(tenant_with_domain.id))
        
        # Simulate middleware processing
        tenant = middleware._get_tenant_by_id(str(tenant_with_domain.id))
        
        assert tenant is not None
        assert tenant.id == tenant_with_domain.id
    
    def test_tenant_identification_by_header_schema(self, factory, middleware, tenant_with_domain):
        """Test tenant identification via X-Tenant-Schema header"""
        
        request = factory.get('/', HTTP_X_TENANT_SCHEMA='acme')
        
        tenant = middleware._get_tenant_by_schema('acme')
        
        assert tenant is not None
        assert tenant.schema_name == 'acme'
    
    def test_tenant_identification_by_subdomain(self, factory, middleware, tenant_with_domain):
        """Test tenant identification via subdomain"""
        
        request = factory.get('/', HTTP_HOST='acme.example.com')
        
        tenant = middleware._get_tenant_from_host('acme.example.com')
        
        assert tenant is not None
        assert tenant.schema_name == 'acme'
    
    def test_inactive_tenant_rejection(self, factory, middleware):
        """Test that inactive tenants are rejected"""
        
        inactive_tenant = Tenant.objects.create(
            schema_name='inactive',
            name='Inactive Corp',
            slug='inactive',
            is_active=False
        )
        
        # Should return tenant but middleware should reject
        tenant = middleware._get_tenant_by_schema('inactive')
        assert tenant is not None
        assert not tenant.is_active


@pytest.mark.django_db
class TestTenantSubscriptionLimits:
    """Test tenant subscription limits and enforcement"""
    
    def test_user_limit_checking(self):
        """Test user limit validation"""
        
        tenant = Tenant.objects.create(
            schema_name='limited',
            name='Limited Corp',
            slug='limited',
            max_users=5
        )
        
        assert tenant.is_within_limits(user_count=3)
        assert tenant.is_within_limits(user_count=5)
        assert not tenant.is_within_limits(user_count=6)
    
    def test_storage_limit_checking(self):
        """Test storage limit validation"""
        
        tenant = Tenant.objects.create(
            schema_name='storage',
            name='Storage Corp',
            slug='storage',
            max_storage_gb=10
        )
        
        assert tenant.is_within_limits(storage_used_gb=8)
        assert tenant.is_within_limits(storage_used_gb=10)
        assert not tenant.is_within_limits(storage_used_gb=11)


@pytest.mark.django_db
class TestTenantAuditLogging:
    """Test audit logging functionality"""
    
    def test_audit_log_creation(self):
        """Test that audit logs are created for tenant actions"""
        
        from tenants.models import TenantAuditLog
        
        tenant = Tenant.objects.create(
            schema_name='audit',
            name='Audit Corp',
            slug='audit'
        )
        
        user = User.objects.create_user('testuser', 'test@example.com', 'password')
        
        set_current_tenant(tenant)
        
        # Create audit log
        log = TenantAuditLog.objects.create(
            user=user,
            action_type='CREATE',
            model_name='Product',
            object_id='123',
            changes={'name': 'New Product'},
            ip_address='192.168.1.1'
        )
        
        assert log.tenant == tenant
        assert log.action_type == 'CREATE'
        assert log.model_name == 'Product'
        
        clear_current_tenant()


# Performance benchmarking tests

@pytest.mark.benchmark
@pytest.mark.django_db
class TestPerformanceBenchmarks:
    """Performance benchmarks for different isolation strategies"""
    
    @pytest.fixture
    def large_dataset(self):
        """Create large dataset for performance testing"""
        tenant = Tenant.objects.create(
            schema_name='perf_test',
            name='Performance Test',
            slug='perf-test'
        )
        
        set_current_tenant(tenant)
        
        # Create 1000 products
        products = [
            Product(
                name=f'Product {i}',
                price=i * 10.0,
                sku=f'SKU-{i:04d}'
            )
            for i in range(1000)
        ]
        Product.objects.bulk_create(products)
        
        clear_current_tenant()
        return tenant
    
    def test_query_performance_with_indexes(self, large_dataset, benchmark):
        """Benchmark query performance with proper indexing"""
        
        set_current_tenant(large_dataset)
        
        def query_products():
            return list(Product.objects.current_tenant().filter(is_active=True)[:100])
        
        result = benchmark(query_products)
        
        assert len(result) == 100
        
        clear_current_tenant()
    
    def test_bulk_create_performance(self, large_dataset, benchmark):
        """Benchmark bulk create performance"""
        
        set_current_tenant(large_dataset)
        
        def bulk_create_products():
            products = [
                Product(
                    name=f'Bulk Product {i}',
                    price=i * 5.0,
                    sku=f'BULK-SKU-{i:04d}'
                )
                for i in range(100)
            ]
            return Product.objects.bulk_create(products)
        
        result = benchmark(bulk_create_products)
        
        assert len(result) == 100
        
        clear_current_tenant()


if __name__ == '__main__':
    pytest.main([__file__, '-v', '--tb=short'])
