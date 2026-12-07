"""Keep admission on the deployment runner and fail tool prerequisites before expensive jobs."""
import pathlib,re,unittest
ROOT=pathlib.Path(__file__).resolve().parents[4]
WORKFLOW=ROOT/'.github/workflows/v656-production-release.yml'
class RunnerContractTests(unittest.TestCase):
 def jobs(self):
  text=WORKFLOW.read_text(encoding='utf-8');start=text.index('\njobs:\n');body=text[start:];parts=list(re.finditer(r'^  (validate|quality|build|deploy):\n',body,re.M));return {m.group(1):body[m.start():parts[i+1].start()if i+1<len(parts)else len(body)]for i,m in enumerate(parts)}
 def test_admission_uses_same_deployment_runner(self):
  jobs=self.jobs();expected="runs-on: ${{ vars.PRODUCTION_RUNNER_LABEL || 'ubuntu-latest' }}"
  self.assertIn(expected,jobs['validate']);self.assertIn(expected,jobs['deploy'])
  self.assertIn("if: github.ref == 'refs/heads/main'",jobs['validate'])
  self.assertIn('permissions:\n      contents: read\n      actions: read',jobs['validate']);self.assertNotIn('packages: write',jobs['validate'])
 def test_preflight_precedes_checkout_and_expensive_quality(self):
  jobs=self.jobs();v=jobs['validate']
  self.assertLess(v.index('Verify deployment runner toolchain'),v.index('Check out exact frozen source'))
  self.assertIn("@('python','git','ssh','pwsh','bash')",v);self.assertIn('ssl.create_default_context()',v)
  self.assertIn('needs: validate',jobs['quality']);self.assertIn('needs: [validate, quality]',jobs['build']);self.assertIn('needs: [validate, quality, build]',jobs['deploy'])
  self.assertNotIn('VM_SSH_PRIVATE_KEY',v)
if __name__=='__main__':unittest.main()
