"""
Management Command: Create and Provision Tenants
Supports all three isolation strategies
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, connections
from django.core.management import call_command
from django.conf import settings
import sys

from tenants.models import Tenant, Domain


class Command(BaseCommand):
    help = 'Create and provision a new tenant with specified isolation strategy'
    
    def add_arguments(self, parser):
        parser.add_argument(
            'schema_name',
            type=str,
            help='Schema name for the tenant (lowercase, alphanumeric + underscore)'
        )
        
        parser.add_argument(
            '--name',
            type=str,
            required=True,
            help='Organization name'
        )
        
        parser.add_argument(
            '--slug',
            type=str,
            required=True,
            help='URL-friendly slug'
        )
        
        parser.add_argument(
            '--strategy',
            type=str,
            choices=['SHARED_SCHEMA', 'SEPARATE_SCHEMAS', 'SEPARATE_DATABASES'],
            default='SHARED_SCHEMA',
            help='Isolation strategy'
        )
        
        parser.add_argument(
            '--domain',
            type=str,
            help='Primary domain for tenant'
        )
        
        parser.add_argument(
            '--plan',
            type=str,
            choices=['FREE', 'STARTER', 'PROFESSIONAL', 'ENTERPRISE'],
            default='FREE',
            help='Subscription plan'
        )
        
        parser.add_argument(
            '--database-host',
            type=str,
            default='localhost',
            help='Database host (for SEPARATE_DATABASES strategy)'
        )
    
    def handle(self, *args, **options):
        schema_name = options['schema_name']
        name = options['name']
        slug = options['slug']
        strategy = options['strategy']
        domain = options.get('domain')
        plan = options['plan']
        db_host = options['database_host']
        
        self.stdout.write(self.style.WARNING(f'\n🚀 Provisioning tenant: {name}'))
        self.stdout.write(f'   Schema: {schema_name}')
        self.stdout.write(f'   Strategy: {strategy}')
        
        try:
            # Step 1: Create tenant record
            self.stdout.write(f'\n📝 Step 1/4: Creating tenant record...')
            tenant = self._create_tenant_record(
                schema_name, name, slug, strategy, plan, db_host
            )
            self.stdout.write(self.style.SUCCESS('   ✓ Tenant record created'))
            
            # Step 2: Setup isolation strategy
            self.stdout.write(f'\n🔧 Step 2/4: Setting up {strategy}...')
            if strategy == 'SEPARATE_SCHEMAS':
                self._create_schema(schema_name)
            elif strategy == 'SEPARATE_DATABASES':
                self._create_database(tenant)
            self.stdout.write(self.style.SUCCESS(f'   ✓ {strategy} configured'))
            
            # Step 3: Run migrations
            self.stdout.write(f'\n🔄 Step 3/4: Running migrations...')
            self._run_migrations(tenant, strategy)
            self.stdout.write(self.style.SUCCESS('   ✓ Migrations completed'))
            
            # Step 4: Setup domain
            if domain:
                self.stdout.write(f'\n🌐 Step 4/4: Configuring domain...')
                self._create_domain(tenant, domain)
                self.stdout.write(self.style.SUCCESS(f'   ✓ Domain configured: {domain}'))
            else:
                self.stdout.write(f'\n⏭️  Step 4/4: Skipped (no domain specified)')
            
            # Success summary
            self.stdout.write(self.style.SUCCESS(f'\n✅ Tenant provisioned successfully!'))
            self.stdout.write(f'\n📋 Tenant Details:')
            self.stdout.write(f'   ID: {tenant.id}')
            self.stdout.write(f'   Schema: {tenant.schema_name}')
            self.stdout.write(f'   Slug: {tenant.slug}')
            self.stdout.write(f'   Strategy: {tenant.isolation_strategy}')
            self.stdout.write(f'   Plan: {tenant.subscription_plan}')
            if domain:
                self.stdout.write(f'   Domain: {domain}')
            
            self.stdout.write(f'\n🔑 Access Methods:')
            self.stdout.write(f'   Header: X-Tenant-ID: {tenant.id}')
            self.stdout.write(f'   Header: X-Tenant-Schema: {tenant.schema_name}')
            if domain:
                self.stdout.write(f'   URL: http://{domain}')
            
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'\n❌ Error: {str(e)}'))
            raise CommandError(f'Tenant provisioning failed: {str(e)}')
    
    def _create_tenant_record(self, schema_name, name, slug, strategy, plan, db_host):
        """Create tenant record in database"""
        
        # Check if tenant already exists
        if Tenant.objects.filter(schema_name=schema_name).exists():
            raise CommandError(f'Tenant with schema_name "{schema_name}" already exists')
        
        if Tenant.objects.filter(slug=slug).exists():
            raise CommandError(f'Tenant with slug "{slug}" already exists')
        
        tenant_data = {
            'schema_name': schema_name,
            'name': name,
            'slug': slug,
            'isolation_strategy': strategy,
            'subscription_plan': plan,
        }
        
        # Add database config for SEPARATE_DATABASES
        if strategy == 'SEPARATE_DATABASES':
            tenant_data.update({
                'database_name': f'tenant_{schema_name}',
                'database_host': db_host,
                'database_port': 5432,
            })
        
        tenant = Tenant.objects.create(**tenant_data)
        return tenant
    
    def _create_schema(self, schema_name):
        """Create PostgreSQL schema for SEPARATE_SCHEMAS strategy"""
        
        with connection.cursor() as cursor:
            # Create schema
            cursor.execute(f'CREATE SCHEMA IF NOT EXISTS {schema_name}')
            
            # Grant permissions
            cursor.execute(f'GRANT ALL ON SCHEMA {schema_name} TO {settings.DATABASES["default"]["USER"]}')
            
            self.stdout.write(f'   Schema "{schema_name}" created')
    
    def _create_database(self, tenant):
        """Create separate database for SEPARATE_DATABASES strategy"""
        
        db_name = tenant.database_name
        
        with connection.cursor() as cursor:
            # Check if database exists
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s",
                [db_name]
            )
            
            if cursor.fetchone():
                self.stdout.write(self.style.WARNING(f'   Database "{db_name}" already exists'))
                return
            
            # Create database
            cursor.execute(f'CREATE DATABASE {db_name}')
            
            self.stdout.write(f'   Database "{db_name}" created')
        
        # Register database connection
        connections.databases[db_name] = {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': db_name,
            'USER': settings.DATABASES['default']['USER'],
            'PASSWORD': settings.DATABASES['default']['PASSWORD'],
            'HOST': tenant.database_host,
            'PORT': tenant.database_port,
        }
    
    def _run_migrations(self, tenant, strategy):
        """Run migrations based on isolation strategy"""
        
        if strategy == 'SHARED_SCHEMA':
            # Migrations already run on default database
            self.stdout.write('   Using existing schema')
            
        elif strategy == 'SEPARATE_SCHEMAS':
            # Set search path and run migrations
            with connection.cursor() as cursor:
                cursor.execute(f'SET search_path TO {tenant.schema_name}, public')
            
            call_command('migrate', '--database', 'default', verbosity=0)
            
        elif strategy == 'SEPARATE_DATABASES':
            # Run migrations on separate database
            call_command('migrate', '--database', tenant.database_name, verbosity=0)
    
    def _create_domain(self, tenant, domain):
        """Create domain mapping for tenant"""
        
        if Domain.objects.filter(domain=domain).exists():
            raise CommandError(f'Domain "{domain}" already exists')
        
        Domain.objects.create(
            tenant=tenant,
            domain=domain,
            is_primary=True,
            is_verified=True
        )


class Command(BaseCommand):
    help = 'Create sample tenants for testing'
    
    def handle(self, *args, **options):
        self.stdout.write(self.style.WARNING('\n🎭 Creating sample tenants...'))
        
        sample_tenants = [
            {
                'schema_name': 'acme',
                'name': 'Acme Corporation',
                'slug': 'acme',
                'strategy': 'SHARED_SCHEMA',
                'domain': 'acme.example.com',
                'plan': 'PROFESSIONAL',
            },
            {
                'schema_name': 'globex',
                'name': 'Globex Corporation',
                'slug': 'globex',
                'strategy': 'SHARED_SCHEMA',
                'domain': 'globex.example.com',
                'plan': 'ENTERPRISE',
            },
            {
                'schema_name': 'initech',
                'name': 'Initech Industries',
                'slug': 'initech',
                'strategy': 'SHARED_SCHEMA',
                'domain': 'initech.example.com',
                'plan': 'STARTER',
            },
        ]
        
        created_count = 0
        skipped_count = 0
        
        for tenant_data in sample_tenants:
            try:
                # Check if exists
                if Tenant.objects.filter(schema_name=tenant_data['schema_name']).exists():
                    self.stdout.write(
                        self.style.WARNING(f'⏭️  Skipped: {tenant_data["name"]} (already exists)')
                    )
                    skipped_count += 1
                    continue
                
                # Create tenant
                tenant = Tenant.objects.create(
                    schema_name=tenant_data['schema_name'],
                    name=tenant_data['name'],
                    slug=tenant_data['slug'],
                    isolation_strategy=tenant_data['strategy'],
                    subscription_plan=tenant_data['plan'],
                )
                
                # Create domain
                Domain.objects.create(
                    tenant=tenant,
                    domain=tenant_data['domain'],
                    is_primary=True,
                    is_verified=True,
                )
                
                self.stdout.write(
                    self.style.SUCCESS(f'✓ Created: {tenant_data["name"]} ({tenant_data["domain"]})')
                )
                created_count += 1
                
            except Exception as e:
                self.stdout.write(
                    self.style.ERROR(f'❌ Error creating {tenant_data["name"]}: {str(e)}')
                )
        
        self.stdout.write(
            self.style.SUCCESS(f'\n✅ Sample tenant creation complete!')
        )
        self.stdout.write(f'   Created: {created_count}')
        self.stdout.write(f'   Skipped: {skipped_count}')
