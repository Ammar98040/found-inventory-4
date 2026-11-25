from django.test import TestCase, Client, RequestFactory, override_settings
from django.contrib.auth.models import User
from django.urls import reverse
from inventory_app.models import Product, Order, Warehouse, Location
from inventory_app.views import process_excel_data
import json
from unittest.mock import patch, MagicMock

class SystemScenarioTest(TestCase):
    def setUp(self):
        # Setup User
        self.user = User.objects.create_superuser(username='admin', password='password')
        self.client = Client()
        self.client.login(username='admin', password='password')
        self.factory = RequestFactory()
        
        # Setup Warehouse
        self.warehouse = Warehouse.objects.create(name='Main Warehouse')

    def test_pages_connectivity(self):
        """Test that key pages load correctly (Connectivity Check)"""
        pages = [
            'inventory_app:dashboard',
            'inventory_app:products_list',
            'inventory_app:orders_list',
            'inventory_app:import_products_excel', # Fixed URL name
            'inventory_app:data_deletion',
        ]
        print("\n--- Testing Page Connectivity ---")
        for page_name in pages:
            url = reverse(page_name)
            response = self.client.get(url)
            print(f"Testing {url}: Status {response.status_code}")
            self.assertEqual(response.status_code, 200, f"Failed to load {page_name}")

    def _run_excel_import(self, headers, rows, mapping, conflict='skip'):
        """يشغّل process_excel_data بجلسة تحتوي بيانات Excel ويرجع الاستجابة كقاموس."""
        request = self.factory.post(
            reverse('inventory_app:process_excel_data'),
            data=json.dumps({'column_mapping': mapping, 'conflict_resolution': conflict}),
            content_type='application/json',
        )
        request.user = self.user
        request.session = {'excel_data': {'headers': headers, 'data': rows}}
        response = process_excel_data(request)
        return response.status_code, json.loads(response.content)

    def test_excel_import_optional_columns_and_required_name(self):
        """الأعمدة الاختيارية (السعر، الحاوية) تُطبَّق، والصف بدون اسم يُرفض مع رسالة خطأ."""
        print("\n--- Testing Excel Import (Optional Columns) ---")
        headers = ['Model', 'Qty', 'Name', 'Price', 'Container']
        rows = [
            ['M1', 10, 'Test Name', '12.5', 'Box A'],
            ['M2', 20, None, None, None],  # بلا اسم: الاسم مطلوب في الاستيراد الحالي
        ]
        mapping = {'product_number': 0, 'total_quantity': 1, 'name': 2, 'price': 3, 'container': 4}

        status, body = self._run_excel_import(headers, rows, mapping)

        self.assertEqual(status, 200)
        self.assertTrue(body.get('success'), body)
        self.assertEqual(body['results']['added'], 1)
        self.assertEqual(len(body['results']['errors']), 1)
        p1 = Product.objects.get(product_number='M1')
        self.assertEqual((p1.name, p1.quantity, str(p1.price)), ('Test Name', 10, '12.50'))
        self.assertEqual(p1.container.name, 'Box A')
        self.assertIsNone(p1.category)  # الفئة ليست جزءاً من الاستيراد
        self.assertFalse(Product.objects.filter(product_number='M2').exists())

    def test_excel_import_conflict_resolution_and_missing_required_mapping(self):
        """السلوك عند وجود منتج مسبقاً (skip/update/replace) ورفض الطلب إن نقص عمود مطلوب."""
        headers = ['Model', 'Qty', 'Name']
        rows = [['M1', 10, 'First']]
        mapping = {'product_number': 0, 'total_quantity': 1, 'name': 2}
        self._run_excel_import(headers, rows, mapping)
        self.assertEqual(Product.objects.get(product_number='M1').quantity, 10)

        _, skipped = self._run_excel_import(headers, rows, mapping, conflict='skip')
        self.assertEqual(skipped['results']['skipped'], 1)
        self.assertEqual(Product.objects.get(product_number='M1').quantity, 10)

        _, updated = self._run_excel_import(headers, rows, mapping, conflict='update')
        self.assertEqual(updated['results']['updated'], 1)
        self.assertEqual(Product.objects.get(product_number='M1').quantity, 20)

        self._run_excel_import(headers, rows, mapping, conflict='replace')
        self.assertEqual(Product.objects.get(product_number='M1').quantity, 10)

        status, body = self._run_excel_import(headers, rows, {'product_number': 0, 'total_quantity': 1})
        self.assertEqual(status, 400)
        self.assertIn('name', body['error'])

    def test_strict_product_search(self):
        """Test Strict Product Number Search (No Partial Matching for Numbers)"""
        print("\n--- Testing Strict Product Search ---")
        
        # Create Orders with confusing product numbers
        # Order 1: Exact "2388"
        Order.objects.create(
            order_number="ORD-001",
            products_data=[
                {"product_number": "2388", "name": "Exact Match", "quantity": 5}
            ],
            total_products=1,
            total_quantities=5,
            recipient_name="Recipient A"
        )
        
        # Order 2: "2388-1" (Should NOT match "2388")
        Order.objects.create(
            order_number="ORD-002",
            products_data=[
                {"product_number": "2388-1", "name": "Partial Match", "quantity": 3}
            ],
            total_products=1,
            total_quantities=3,
            recipient_name="Recipient B"
        )
        
        # Order 3: " 2388 " (Whitespace - Should Match "2388")
        Order.objects.create(
            order_number="ORD-003",
            products_data=[
                {"product_number": " 2388 ", "name": "Whitespace Match", "quantity": 2}
            ],
            total_products=1,
            total_quantities=2,
            recipient_name="Recipient C"
        )
        
        # Order 4: Multi-product order (2388 is first, something else is second)
        # This catches the bug where loop logic was checking only the last item
        Order.objects.create(
            order_number="ORD-004",
            products_data=[
                {"product_number": "2388", "name": "Exact Match First", "quantity": 10},
                {"product_number": "9999", "name": "Other Product", "quantity": 5}
            ],
            total_products=2,
            total_quantities=15,
            recipient_name="Recipient D"
        )
        
        # Test Search for "2388"
        url = reverse('inventory_app:search_order_history')
        response = self.client.get(url, {'q': '2388'})
        data = response.json()
        
        self.assertTrue(data['success'])
        
        # Calculate expected total: 
        # ORD-001: 5
        # ORD-003: 2
        # ORD-004: 10 (Should be found!)
        # Total = 17
        self.assertEqual(data['stats']['total_withdrawn'], 17, "Search should find '2388' even if it is not the last item in the list")
        
        recipients = {r['name']: r['count'] for r in data['stats']['top_recipients']}
        self.assertIn('Recipient A', recipients)
        self.assertIn('Recipient C', recipients)
        self.assertIn('Recipient D', recipients)
        self.assertNotIn('Recipient B', recipients)
        
        print("Strict Search Logic Verified: '2388-1' excluded when searching '2388'.")

    def test_orders_list_filtering(self):
        """Test Orders List Page Filtering (Whitespace and Strictness)"""
        print("\n--- Testing Orders List Filtering ---")
        
        # Create Orders
        Order.objects.create(
            order_number="ORD-101",
            products_data=[
                {"product_number": " 502 ", "name": "Prod 502", "quantity": 10}
            ],
            recipient_name="User X",
            total_products=1, total_quantities=10
        )
        Order.objects.create(
            order_number="ORD-102",
            products_data=[
                {"product_number": "502-1", "name": "Prod 502-1", "quantity": 5}
            ],
            recipient_name="User X",
            total_products=1, total_quantities=5
        )
        
        # Filter by recipient and product_number "502"
        url = reverse('inventory_app:orders_list')
        response = self.client.get(url, {'recipient': 'User X', 'product_query': '502'})
        
        # Verify context
        recipient_items = response.context['recipient_items']
        
        # Should only find ORD-101 (quantity 10)
        # Should NOT find ORD-102 (quantity 5)
        self.assertEqual(len(recipient_items), 1)
        self.assertEqual(recipient_items[0]['quantity'], 10)
        self.assertEqual(recipient_items[0]['product_number'].strip(), "502")
        
        print("Orders List Filtering Verified: Found ' 502 ' with query '502', ignored '502-1'.")

    @patch('playwright.sync_api.sync_playwright')
    def test_order_pdf_export(self, mock_playwright_func):
        """Test Order PDF Export (Mocking Playwright)"""
        print("\n--- Testing Order PDF Export ---")
        
        # Create Order
        product = Product.objects.create(product_number='P-PDF', name='PDF Product', quantity=100)
        order = Order.objects.create(
            user=self.user,
            recipient_name="Test Client",
            products_data=[{'product_number': 'P-PDF', 'quantity': 5, 'name': 'PDF Product'}]
        )
        
        # Mock Playwright context manager
        mock_playwright_obj = MagicMock()
        mock_playwright_func.return_value.__enter__.return_value = mock_playwright_obj
        
        mock_browser = MagicMock()
        mock_playwright_obj.chromium.launch.return_value = mock_browser
        
        mock_page = MagicMock()
        mock_browser.new_page.return_value = mock_page
        mock_page.pdf.return_value = b'%PDF-1.4 mock content'
        
        # Call View
        url = reverse('inventory_app:export_order_pdf', args=[order.id])
        response = self.client.get(url)
        
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.has_header('Content-Disposition'))
        print("PDF Export View Verified (Status 200, PDF Content-Type")

    @override_settings(DATA_DELETE_PASSWORD='test-delete-password')
    def test_data_deletion_password(self):
        """Test Data Deletion Password Validation"""
        print("\n--- Testing Data Deletion Security ---")
        
        url = reverse('inventory_app:delete_data')
        
        # 1. Wrong Password
        data_wrong = {
            'password': 'wrong_password',
            'delete_products': True
        }
        response = self.client.post(url, data_wrong, content_type='application/json')
        # Expect 403 Forbidden
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()['success'])
        
        # 2. Correct Password
        # Create a product to delete
        Product.objects.create(product_number='TO_DELETE', quantity=1)
        self.assertEqual(Product.objects.count(), 1)
        
        data_correct = {
            'password': 'test-delete-password',
            'delete_products': True
        }
        response = self.client.post(url, data_correct, content_type='application/json')
        
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertEqual(Product.objects.count(), 0)
        print("Data Deletion Logic Verified: Password check and deletion working.")

    def test_compact_row(self):
        """Test Compact Row Functionality"""
        print("\n--- Testing Row Compaction ---")
        
        # Create Warehouse
        warehouse = Warehouse.objects.create(name="Test Warehouse", rows_count=5, columns_count=10)
        
        # Create Locations
        l1 = Location.objects.create(warehouse=warehouse, row=1, column=1)
        l2 = Location.objects.create(warehouse=warehouse, row=1, column=2)
        l3 = Location.objects.create(warehouse=warehouse, row=1, column=3)
        l4 = Location.objects.create(warehouse=warehouse, row=1, column=4)
        l5 = Location.objects.create(warehouse=warehouse, row=1, column=5)
        
        # Create Products with gaps: P1 at C1, P2 at C3, P3 at C5
        p1 = Product.objects.create(product_number='P1', name='P1', location=l1, quantity=10)
        p2 = Product.objects.create(product_number='P2', name='P2', location=l3, quantity=10)
        p3 = Product.objects.create(product_number='P3', name='P3', location=l5, quantity=10)
        
        # Verify initial state
        self.assertEqual(p1.location, l1)
        self.assertEqual(p2.location, l3)
        self.assertEqual(p3.location, l5)
        self.assertEqual(Location.objects.filter(row=1, products__isnull=False).count(), 3)
        
        # Call API
        url = reverse('inventory_app:compact_row')
        data = {
            'row': 1,
            'warehouse_id': warehouse.id
        }
        
        # Assuming we need login, but we are using client which might not be logged in as admin?
        # The view has @login_required.
        # We need to create a user and login.
        user = User.objects.create_user(username='testadmin', password='password')
        self.client.force_login(user)
        
        response = self.client.post(url, data, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        
        # Refresh products
        p1.refresh_from_db()
        p2.refresh_from_db()
        p3.refresh_from_db()
        
        # Verify new locations
        # Should be C1, C2, C3
        self.assertEqual(p1.location.column, 1)
        self.assertEqual(p2.location.column, 2)
        self.assertEqual(p3.location.column, 3)
        
        # Verify old locations empty
        self.assertFalse(l4.products.exists())
        self.assertFalse(l5.products.exists())
        
        print("Row Compaction Verified: Gaps filled correctly.")


class DataDeletionPasswordConfigTests(TestCase):
    """كلمة مرور الحذف تأتي من الإعدادات فقط، وبدونها يُرفض الحذف."""

    def setUp(self):
        self.user = User.objects.create_user(username='tester', password='x-pass-123')
        self.client.login(username='tester', password='x-pass-123')
        self.url = reverse('inventory_app:delete_data')

    @override_settings(DATA_DELETE_PASSWORD=None)
    def test_deletion_rejected_when_password_not_configured(self):
        Product.objects.create(product_number='KEEP_ME', quantity=1)
        response = self.client.post(
            self.url, {'password': 'anything', 'delete_products': True}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Product.objects.count(), 1)

    @override_settings(DATA_DELETE_PASSWORD='right-one')
    def test_old_hardcoded_password_no_longer_works(self):
        Product.objects.create(product_number='KEEP_ME', quantity=1)
        response = self.client.post(
            self.url, {'password': 'old-leaked-password', 'delete_products': True}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Product.objects.count(), 1)


class RootAdminPasswordTests(TestCase):
    """ensure_root_admin يقرأ كلمة المرور من الإعدادات ولا يملك قيمة مكتوبة في الكود."""

    def _run_sync(self):
        from inventory_app.signals import ensure_root_admin
        ensure_root_admin(sender=None)

    @override_settings(ROOT_ADMIN_PASSWORD='env-root-password')
    def test_password_comes_from_settings(self):
        self._run_sync()
        root = User.objects.get(username='ammar')
        self.assertTrue(root.check_password('env-root-password'))
        self.assertFalse(root.check_password('old-leaked-password'))
        self.assertTrue(root.is_superuser)

    @override_settings(ROOT_ADMIN_PASSWORD=None)
    def test_new_root_has_unusable_password_when_not_configured(self):
        from unittest.mock import patch
        with patch('inventory_app.signals.ROOT_ADMIN_USERNAME', 'fresh-root'):
            self._run_sync()
        root = User.objects.get(username='fresh-root')
        self.assertFalse(root.has_usable_password())
        self.assertTrue(root.is_superuser)

    @override_settings(ROOT_ADMIN_PASSWORD=None)
    def test_existing_password_untouched_when_not_configured(self):
        root, _ = User.objects.get_or_create(username='ammar')
        root.set_password('keep-this-one')
        root.save()
        self._run_sync()
        root.refresh_from_db()
        self.assertTrue(root.check_password('keep-this-one'))


class ResetSequencesTests(TestCase):
    def test_runs_reset_statements_when_database_has_sequences(self):
        from unittest.mock import patch, MagicMock
        from inventory_app.utils import db_sequences
        fake = MagicMock()
        fake.ops.sequence_reset_sql.return_value = ['SELECT 1;', 'SELECT 2;']
        with patch.object(db_sequences, 'connection', fake):
            count = db_sequences.reset_sequences()
        self.assertEqual(count, 2)
        executed = [c.args[0] for c in fake.cursor.return_value.__enter__.return_value.execute.call_args_list]
        self.assertEqual(executed, ['SELECT 1;', 'SELECT 2;'])

    def test_noop_when_database_has_no_sequences(self):
        from unittest.mock import patch, MagicMock
        from inventory_app.utils import db_sequences
        fake = MagicMock()
        fake.ops.sequence_reset_sql.return_value = []
        with patch.object(db_sequences, 'connection', fake):
            self.assertEqual(db_sequences.reset_sequences(), 0)
        fake.cursor.assert_not_called()


class InvoiceCompanyDetailsTests(TestCase):
    """بيانات الشركة على الفاتورة تأتي من الإعدادات فقط، وليست مكتوبة في القوالب."""

    COMPANY = {
        'name_ar': 'شركة الاختبار', 'address_ar': 'عنوان الاختبار', 'contact_ar': 'جوال: 0500000000',
        'ids_ar': 'س.ت. 111', 'name_en': 'Test Company', 'address_en': 'Test Address',
        'contact_en': 'Mobile: 0500000000', 'ids_en': 'C.R. 111',
    }

    def setUp(self):
        from inventory_app.models import Invoice
        from datetime import date
        self.user = User.objects.create_user(username='inv-tester', password='x-pass-123', is_superuser=True, is_staff=True)
        self.client.login(username='inv-tester', password='x-pass-123')
        self.invoice = Invoice.objects.create(invoice_number='T-1', user='inv-tester', invoice_date=date.today())

    def _pages(self):
        return [self.client.get(reverse('inventory_app:create_invoice')).content.decode(),
                self.client.get(reverse('inventory_app:view_invoice', args=[self.invoice.id])).content.decode()]

    def test_company_values_come_from_settings(self):
        with override_settings(COMPANY=self.COMPANY):
            for html in self._pages():
                for value in ('شركة الاختبار', 'Test Company', 'عنوان الاختبار', 'C.R. 111'):
                    self.assertIn(value, html)

    def test_no_company_data_baked_into_templates(self):
        empty = {key: '' for key in self.COMPANY}
        with override_settings(COMPANY=empty):
            for html in self._pages():
                self.assertNotIn('Test Company', html)
                # الترويسة فارغة تماماً: لا اسم ولا تفاصيل مكتوبة في القالب
                self.assertIn('<div class="name-ar"></div>', html)
                self.assertIn('<div class="name-en"></div>', html)
